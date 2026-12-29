import hashlib
from contextlib import contextmanager
import os
import time
import json
import base64
import mimetypes
import re
from pathlib import Path
from loguru import logger
from versline.services import harnesses
from versline.core.constants import configured_max_retries
from versline.config import settings
from versline.services import ai
from versline.services.ai import track_openai_usage
from versline.services import media, tinyasr
from versline.core.prompts import load_prompt
from versline.utils.common import find_best_text_overlap_point
from versline.services.pricing import TokenTracker


def _provider_error_detail(exc: Exception) -> str:
    """Extract the upstream provider's real error from an OpenAI-SDK error body.

    OpenRouter wraps upstream failures as a generic "Provider returned error";
    the actual reason (and which provider failed) lives in ``error.metadata``.
    """
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        return ""
    err = body.get("error") if isinstance(body.get("error"), dict) else body
    meta = err.get("metadata") if isinstance(err, dict) else None
    if not isinstance(meta, dict):
        return ""
    parts = []
    if meta.get("provider_name"):
        parts.append(f"provider={meta['provider_name']}")
    if meta.get("raw"):
        parts.append(f"raw={str(meta['raw'])[:500]}")
    return f" [{', '.join(parts)}]" if parts else ""


class ContentBlockedError(RuntimeError):
    """Provider refused the content (policy block); retries are pointless."""


# Signs of a content-policy refusal in provider errors/finish reasons (OpenAI, Azure, Gemini, OpenRouter, AvalAI).
_BLOCK_MARKERS_ANYCASE = (
    "content_filter", "content filter", "content_policy", "content policy", "prohibited_content",
    "responsibleaipolicyviolation", "block_reason", "blockedreason", "blocklist",
)
# Gemini enum names; matched case-sensitively so ordinary words like "safety" in other errors don't count.
_BLOCK_MARKERS_EXACT = ("SAFETY", "SPII", "IMAGE_SAFETY")
_BLOCK_FINISH_REASONS = {"content_filter", "safety", "prohibited_content", "blocklist", "spii", "image_safety"}


def _is_content_block(text: object) -> bool:
    """True when an error message / payload looks like a content-policy block."""
    value = str(text or "")
    lowered = value.lower()
    return any(m in lowered for m in _BLOCK_MARKERS_ANYCASE) or any(
        re.search(rf"\b{m}\b", value) for m in _BLOCK_MARKERS_EXACT
    )


def _enum_name(value: object) -> str:
    """'FinishReason.SAFETY' / FinishReason.SAFETY / 'safety' -> 'safety'."""
    name = getattr(value, "name", None) or str(value or "")
    return name.rsplit(".", 1)[-1].strip().lower()


def format_clock(seconds: float) -> str:
    """Seconds -> M:SS, or H:MM:SS past an hour."""
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def uncovered_ranges(chunks: list[dict]) -> list[tuple[float, float]]:
    """Time ranges covered only by skipped chunks.

    ``chunks`` holds {start, end, ok} per chunk. Parts of a skipped chunk that a transcribed neighbour also
    covers (the overlap) are not missing; touching or overlapping gaps are joined into one range.
    """
    covered = sorted((c["start"], c["end"]) for c in chunks if c.get("ok"))
    gaps: list[tuple[float, float]] = []
    for c in sorted((c for c in chunks if not c.get("ok")), key=lambda c: c["start"]):
        pieces = [(c["start"], c["end"])]
        for cs, ce in covered:
            next_pieces = []
            for ps, pe in pieces:
                if ce <= ps or cs >= pe:
                    next_pieces.append((ps, pe))
                    continue
                if cs > ps:
                    next_pieces.append((ps, cs))
                if ce < pe:
                    next_pieces.append((ce, pe))
            pieces = next_pieces
        for ps, pe in pieces:
            if pe - ps < 0.5:
                continue
            if gaps and ps <= gaps[-1][1] + 0.5:
                gaps[-1] = (gaps[-1][0], max(gaps[-1][1], pe))
            else:
                gaps.append((ps, pe))
    return gaps


def _work_dir_for(file_path: str) -> Path:
    """Per-file cache directory, keyed by file stem.

    Two different files sharing a stem (e.g. a/talk.mp3 and b/talk.mp3) must not share one cache, so the
    directory remembers which source it belongs to and a clashing file gets a hash-suffixed directory.
    Directories created before this marker existed are adopted by the first file that asks for them.
    """
    source = str(Path(file_path).resolve())
    original_stem = Path(file_path).stem
    # A valid media filename can leave a stem that Win32 trims as a directory name.
    stem = original_stem.rstrip(" .") if os.name == "nt" else original_stem
    work_root = Path("work_dir")
    base = work_root / stem
    marker = base / "source.txt"
    try:
        if stem != original_stem or (marker.exists() and marker.read_text(encoding="utf-8") != source):
            digest = hashlib.sha1(source.encode("utf-8")).hexdigest()[:8]
            base = work_root / f"{stem}-{digest}"
            marker = base / "source.txt"
        base.mkdir(parents=True, exist_ok=True)
        if not marker.exists():
            marker.write_text(source, encoding="utf-8")
    except OSError as exc:
        logger.warning(f"Could not record cache source in {base}: {exc}")
    return base


class AudioTranscriber:
    def __init__(self, user_note: str | None = None):
        self.json_output = False
        self.tracker = TokenTracker()
        self.user_note = user_note
        # Time ranges left out of the last transcribed file because every model blocked them.
        self.skipped_ranges: list[dict] = []
        try:
            self.transcription_prompt = load_prompt("transcription_prompt.md")
        except FileNotFoundError:
            logger.warning("Default prompt file not found. Using empty prompt.")
            self.transcription_prompt = ""
        # self.json_prompt = ... # handled if needed

    _PROVIDER_ALIASES = {
        "google": "gemini",
        "openai-compatible": "openaicompatible",
        "openai_compatible": "openaicompatible",
        "custom": "openaicompatible",
    }

    @classmethod
    def _normalize_provider(cls, name: str | None) -> str:
        normalized = str(name or "").strip().lower()
        return cls._PROVIDER_ALIASES.get(normalized, normalized)

    def _resolve_provider_name(self) -> str:
        return self._normalize_provider(
            settings.llm.provider
            or os.getenv("VERSLINE_LLM_PROVIDER")
            or "google"
        )

    def fallback_config(self) -> dict | None:
        """LLM settings for the fallback model, or None when no fallback model is configured.

        Empty fallback fields take the main LLM value, except that the key, endpoint and provider-specific
        extras are only inherited when the fallback uses the same provider (a Gemini key must not go to
        OpenRouter). With fallback_own_settings the extras (extra body, AvalAI hint) are never inherited, so a
        second model on the same provider can run without the main model's extra body.
        """
        t = settings.transcription
        model = (t.fallback_model or "").strip()
        if not model:
            return None
        llm = settings.llm
        main_provider = llm.provider or os.getenv("VERSLINE_LLM_PROVIDER") or "google"
        provider = (t.fallback_provider or "").strip() or main_provider
        same = self._normalize_provider(provider) == self._normalize_provider(main_provider)
        inherit_extras = same and not t.fallback_own_settings
        return {
            "provider": provider,
            "model": model,
            "api_key": t.fallback_api_key or (llm.api_key if same else None),
            "api_endpoint": t.fallback_api_endpoint or (llm.api_endpoint if same else None),
            "proxy": t.fallback_proxy or llm.proxy,
            "extra_body": t.fallback_extra_body if t.fallback_extra_body is not None
            else (llm.extra_body if inherit_extras else None),
            "avalai_provider": llm.avalai_provider if inherit_extras else None,
        }

    @staticmethod
    @contextmanager
    def _llm_settings(overrides: dict):
        """Temporarily replace fields of settings.llm (restored even on error)."""
        llm = settings.llm
        saved = {key: getattr(llm, key) for key in overrides}
        try:
            for key, value in overrides.items():
                setattr(llm, key, value)
            yield
        finally:
            for key, value in saved.items():
                setattr(llm, key, value)

    def _transcribe_blocked_chunk(self, error, index, total, chunk_path, prompt, chunk_length, overlap, skip_blocked):
        """A chunk the main model blocked: try the fallback model, else skip it (or re-raise).

        Returns (text, skipped_record); skipped_record is None when the fallback transcribed the chunk.
        """
        main_model = settings.llm.model
        models = [main_model]
        start = index * max(1, chunk_length - overlap)
        try:
            length = media.get_audio_duration(chunk_path) or chunk_length
        except Exception:
            length = chunk_length
        end = start + length
        span = f"{format_clock(start)}–{format_clock(end)}"
        fallback = self.fallback_config()
        last_error = error
        if fallback:
            models.append(fallback["model"])
            logger.warning(
                f"⚠️ [{index+1}/{total}] chunk {span} blocked by {main_model}; "
                f"sending only this chunk to the fallback model {fallback['model']} ({fallback['provider']})"
            )
            try:
                with self._llm_settings(fallback):
                    text = self.transcribe_chunk_with_retry(fallback["model"], chunk_path, prompt)
                logger.info(
                    f"✅ [{index+1}/{total}] chunk {span} transcribed by fallback model {fallback['model']}; "
                    f"the next chunk goes back to {main_model}"
                )
                return text, None
            except ContentBlockedError as e:
                last_error = e
            except ai.MissingAPIKeyError as e:
                raise ai.MissingAPIKeyError(
                    f"Fallback model {fallback['model']}: {e} "
                    "For a fallback on another provider, set VERSLINE_TRANSCRIPTION_FALLBACK_API_KEY "
                    "(or --fallback-api-key)."
                ) from e
        elif not skip_blocked:
            message = (
                f"Chunk {index+1}/{total} ({span}) was blocked by the content policy of {main_model}. "
                "Set a fallback model (VERSLINE_TRANSCRIPTION_FALLBACK_MODEL or --fallback-model) or use "
                "--skip-blocked. Progress up to the previous chunk is saved."
            )
            logger.error(message)
            raise ContentBlockedError(message) from error

        record = {
            "index": index, "start": start, "end": end, "models": models, "reason": str(last_error)[:300],
        }
        logger.warning(f"⏭ [{index+1}/{total}] chunk {span} skipped: blocked by {' and '.join(models)}")
        return self._placeholder(start, end, models), record

    @staticmethod
    def _placeholder(start: float, end: float, models: list) -> str:
        return (
            f"[⚠️ {format_clock(start)} تا {format_clock(end)} پیاده نشد: "
            f"مسدود شده توسط سیاست محتوای سرویس ({', '.join(models)})]"
        )

    def _fix_placeholders(self, blocks: list, skipped: list, ranges: list[dict]) -> None:
        """Make each gap's placeholder name the really missing range (without the overlap neighbours cover).

        Consecutive skipped chunks form one gap, so only the first of them keeps a placeholder.
        """
        for gap in ranges:
            touching = sorted((r["index"] for r in skipped if r["start"] < gap["end"] and r["end"] > gap["start"]))
            for n, index in enumerate(touching):
                if index < len(blocks) and str(blocks[index]).startswith("[⚠️"):
                    blocks[index] = self._placeholder(gap["start"], gap["end"], gap["models"]) if n == 0 else ""

    def _build_avalai_extra_body(self, model_name: str) -> dict | None:
        explicit_provider = (
            (settings.llm.avalai_provider if hasattr(settings.llm, "avalai_provider") else None)
            or os.getenv("VERSLINE_LLM_AVALAI_PROVIDER")
            or os.getenv("VERSLINE_AVALAI_PROVIDER")
        )
        if explicit_provider:
            return {"provider": str(explicit_provider).strip().lower()}

        model = str(model_name or "").strip().lower()
        if model.startswith("gemini"):
            return {"provider": "google"}
        if model.startswith("claude"):
            return {"provider": "anthropic"}
        if model.startswith(("gpt", "o1", "o3", "text-embedding", "whisper")):
            return {"provider": "openai"}
        return None

    def extract_speaker_samples(self, text, sample_length=200):
        if not text:
            return {}
        
        pattern = r'\*\*([^*]+?):\*\*'
        parts = re.split(pattern, text)
        
        speakers = {}
        for i in range(1, len(parts), 2):
            if i + 1 < len(parts):
                speaker_name = parts[i].strip()
                speaker_text = parts[i + 1].strip()
                if speaker_text:
                    sample = speaker_text[-sample_length:].strip()
                    speakers[speaker_name] = sample
        return speakers

    def extract_all_speaker_samples_from_all_chunks(self, transcriptions):
        all_speakers = {}
        for transcription in transcriptions:
            chunk_speakers = self.extract_speaker_samples(transcription, sample_length=300)
            all_speakers.update(chunk_speakers)
        return all_speakers

    def build_prompt_with_context(self, base_prompt, chunk_index, speaker_samples=None):
        if chunk_index == 0 or not speaker_samples:
            prompt = base_prompt
        else:
            speaker_examples = []
            for speaker_name, sample in speaker_samples.items():
                speaker_examples.append(f"- **{speaker_name}:** «{sample}»")
            
            speaker_list_text = "\n".join(speaker_examples)
            
            context_instruction = f"""
[بخش ۳: زمینه و نمونه صدای گویندگان از چانک‌های قبلی]
⚠️ این چانک ادامه چانک‌های قبلی است. تاکنون، گویندگان زیر شناسایی شده‌اند و نمونه‌ای از آخرین صحبت‌های هرکدام را در زیر می‌بینی:

{speaker_list_text}

**دستورالعمل مهم برای شناسایی گویندگان در این چانک:**
1. با شنیدن صدا در این چانک، آن را با نمونه‌های بالا مقایسه کن
2. اگر صدایی شبیه به یکی از گویندگان بالا بود، حتماً از همان نام استفاده کن (مثلاً اگر صدا شبیه گوینده اول است، باز هم بنویس "گوینده اول")
3. **فقط در صورتی** که صدای کاملاً جدید و متفاوتی شنیدی که با هیچ‌کدام از بالا مطابقت ندارد، گوینده جدید اضافه کن
4. ترتیب صحبت کردن در این چانک ممکن است متفاوت باشد؛ مهم این است که صدا را تشخیص دهی نه ترتیب

مثال: اگر در این چانک ابتدا گوینده دوم صحبت کند و بعد گوینده اول، باید بنویسی:
**گوینده دوم:** ...
**گوینده اول:** ...
"""
            parts = base_prompt.split('[بخش ۴:', 1)
            if len(parts) == 2:
                prompt = parts[0] + context_instruction + '\n[بخش ۴:' + parts[1]
            else:
                parts2 = base_prompt.split('[بخش ۴', 1)
                if len(parts2) == 2:
                    prompt = parts2[0] + context_instruction + '\n[بخش ۴' + parts2[1]
                else:
                    prompt = base_prompt + '\n' + context_instruction

        if self.user_note:
            prompt = prompt + f"\n\n---\n\n**Additional instructions from user:**\n{self.user_note}"

        return prompt

    def save_progress(self, progress_file: str, chunk_index: int, transcriptions: list, chunk_meta: dict | None = None, speaker_samples: dict | None = None, skipped: list | None = None):
        data = {
            "last_chunk_index": chunk_index,
            "transcriptions": transcriptions
        }
        if speaker_samples is not None:
            data["speaker_samples"] = speaker_samples
        if skipped is not None:
            data["skipped"] = skipped
        if chunk_meta is not None:
            data["chunk_meta"] = chunk_meta
        else:
             if os.path.exists(progress_file):
                try:
                    with open(progress_file, "r", encoding="utf-8") as f:
                        old = json.load(f)
                        if "chunk_meta" in old:
                            data["chunk_meta"] = old["chunk_meta"]
                except Exception:
                    pass
        
        with open(progress_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.debug(f"💾 Progress saved at chunk {chunk_index}")

    def load_progress(self, progress_file: str):
        if not os.path.exists(progress_file):
            return 0, [], None, None
        try:
            with open(progress_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            last_index = data.get("last_chunk_index", 0)
            transcriptions = data.get("transcriptions", [])
            chunk_meta = data.get("chunk_meta", None)
            speaker_samples = data.get("speaker_samples", None)
            logger.info(f"📥 Resumed from chunk {last_index}, {len(transcriptions)} chunks already transcribed")
            return last_index, transcriptions, chunk_meta, speaker_samples
        except Exception as e:
            logger.error(f"⚠️ Error loading progress: {e}")
            return 0, [], None, None

    @staticmethod
    def load_skipped(progress_file: str) -> list:
        """Chunks skipped in an earlier (interrupted) run of this file, as saved in progress.json."""
        try:
            with open(progress_file, "r", encoding="utf-8") as f:
                skipped = json.load(f).get("skipped") or []
            return [r for r in skipped if isinstance(r, dict)]
        except (OSError, ValueError):
            return []

    def transcribe_chunk_with_retry(self, model_name, audio_path, prompt, max_retries=None):
        if harnesses.active("audio"):
            def valid(data):
                return (isinstance(data, dict) and isinstance(data.get("text"), str)
                        and isinstance(data.get("segments"), list))

            return harnesses.generate(prompt, self.tracker, kind="audio", attachment=audio_path,
                                      validate=valid if self.json_output else None)
        chunk_name = Path(audio_path).name
        max_retries = max_retries or configured_max_retries()
        for attempt in range(max_retries):
            try:
                provider = self._resolve_provider_name()

                logger.info(f"[{chunk_name}] attempt {attempt+1}/{max_retries} — provider={provider}, model={model_name}")
                
                result = None
                if self._uses_stt_api(provider, model_name):
                    ai.require_api_key(settings.llm, "openai")
                    logger.info(f"[{chunk_name}] {model_name} is a speech-to-text model — using the /audio/transcriptions endpoint")
                    result = self.transcribe_chunk_via_stt_api(model_name, audio_path, max_retries=1, stt=self._llm_stt_config(provider))
                elif provider == "gemini":
                    client = ai.configure_gemini(settings.llm)
                    result = self.transcribe_audio_chunk_by_gemini(client, model_name, audio_path, prompt)
                elif provider == "openai": # OpenAI
                    client = ai.configure_openai(settings.llm)
                    result = self.transcribe_audio_chunk_by_openaicompatible(client, model_name, audio_path, prompt, provider=provider)
                elif provider == "avalai":
                    # Temporarily set endpoint for AvalAI, respecting user-configured endpoint
                    original_endpoint = settings.llm.api_endpoint
                    effective_endpoint = original_endpoint or "https://api.avalai.ir/v1"
                    if original_endpoint and original_endpoint != "https://api.avalai.ir/v1":
                        logger.debug(f"[avalai] Using custom endpoint from config: {original_endpoint}")
                    settings.llm.api_endpoint = effective_endpoint
                    try:
                        client = ai.configure_openai(settings.llm)
                        result = self.transcribe_audio_chunk_by_openaicompatible(client, model_name, audio_path, prompt, provider=provider)
                    finally:
                        settings.llm.api_endpoint = original_endpoint
                elif provider == "openaicompatible":
                    client = ai.configure_openai(settings.llm)
                    result = self.transcribe_audio_chunk_by_openaicompatible(client, model_name, audio_path, prompt, provider=provider)
                elif provider == "openrouter":
                    original_endpoint = settings.llm.api_endpoint
                    settings.llm.api_endpoint = "https://openrouter.ai/api/v1"
                    try:
                        client = ai.configure_openai(settings.llm)
                        result = self.transcribe_audio_chunk_by_openaicompatible(client, model_name, audio_path, prompt, provider=provider, mode="responses") # OpenRouter often supports standard chat
                    finally:
                        settings.llm.api_endpoint = original_endpoint
                else:
                     logger.warning(f"Unknown provider {provider}, trying OpenAI Compatible default")
                     client = ai.configure_openai(settings.llm)
                     result = self.transcribe_audio_chunk_by_openaicompatible(client, model_name, audio_path, prompt, provider=provider)

                if result and result.strip():
                    return result
                raise RuntimeError("Empty transcription result (model returned blank response)")
            except ContentBlockedError as e:
                logger.warning(f"[{chunk_name}] blocked by {model_name}: {e}")
                raise
            except ai.MissingAPIKeyError as e:
                logger.error(f"[{chunk_name}] {e}")
                raise
            except Exception as e:
                if _is_content_block(e):
                    logger.warning(f"[{chunk_name}] blocked by {model_name}: {e}")
                    raise ContentBlockedError(f"Request blocked by provider content policy: {e}") from e
                endpoint_hint = getattr(settings.llm, "api_endpoint", None) or "(default)"
                if attempt < max_retries - 1:
                    wait_time = (attempt + 1) * 5
                    logger.warning(
                        f"[{chunk_name}] attempt {attempt+1} failed — {type(e).__name__}: {e} "
                        f"(endpoint={endpoint_hint}, model={model_name}). Retrying in {wait_time}s…"
                    )
                    time.sleep(wait_time)
                else:
                    logger.error(
                        f"[{chunk_name}] all {max_retries} attempts failed — "
                        f"{type(e).__name__}: {e} (endpoint={endpoint_hint}, model={model_name})"
                    )
                    raise

    def transcribe_audio_chunk_by_gemini(self, client, model_name, audio_path, prompt):
        if client is None:
            return None
        try:
            # Upload logic ... 
            # Simplified for brevity, assume updated library logic
            uploaded_file = client.files.upload(file=audio_path)
            
            # Wait for processing
            while uploaded_file.state.name == "PROCESSING":
                time.sleep(2)
                uploaded_file = client.files.get(name=uploaded_file.name)
                
            if uploaded_file.state.name == "FAILED":
                 raise ValueError("File processing failed")

            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=[prompt, uploaded_file]
                )
            finally:
                try:
                    client.files.delete(name=uploaded_file.name)
                except Exception as cleanup_error:
                    logger.debug(f"Could not delete uploaded Gemini file: {cleanup_error}")

            if response.usage_metadata:
                self.tracker.add_usage(
                    response.usage_metadata.prompt_token_count,
                    response.usage_metadata.candidates_token_count
                )

            feedback = getattr(response, "prompt_feedback", None)
            block_reason = getattr(feedback, "block_reason", None) if feedback else None
            if block_reason:
                raise ContentBlockedError(
                    f"Request blocked by Gemini content policy (block_reason={_enum_name(block_reason).upper()})"
                )
            text = response.text
            if not (text and text.strip()):
                candidates = getattr(response, "candidates", None) or []
                finish = _enum_name(getattr(candidates[0], "finish_reason", None)) if candidates else ""
                if finish in _BLOCK_FINISH_REASONS:
                    raise ContentBlockedError(
                        f"Response blocked by Gemini content policy (finish_reason={finish.upper()})"
                    )
            return text
        except ContentBlockedError:
            raise
        except Exception as e:
            logger.error(f"Gemini Error: {e}")
            if _is_content_block(e):
                raise ContentBlockedError(f"Request blocked by Gemini content policy: {e}") from e
            raise

    def _normalize_native_segments(self, segments):
        normalized = []
        for seg in segments or []:
            try:
                start = float(seg.get("start"))
                end = float(seg.get("end"))
            except Exception:
                continue
            text = str(seg.get("text", "")).strip()
            if not text:
                continue
            normalized.append({"start": start, "end": end, "text": text})
        return normalized

    @staticmethod
    def _is_degenerate_segments(segments, max_single_span: float = 60.0) -> bool:
        """A single segment spanning a long stretch means the API ignored segmentation."""
        return len(segments) == 1 and (segments[0]["end"] - segments[0]["start"]) > max_single_span

    def _words_to_segments(self, words, max_gap: float = 0.8, max_len: float = 12.0):
        """Group word-level timestamps (e.g. ElevenLabs Scribe) into sentence-like segments."""
        segments = []
        cur = None
        for w in words or []:
            if (w.get("type") or "word") != "word":
                continue
            try:
                start = float(w.get("start"))
                end = float(w.get("end"))
            except Exception:
                continue
            token = str(w.get("word") or w.get("text") or "").strip()
            if not token:
                continue
            if cur and (start - cur["end"] > max_gap or end - cur["start"] > max_len):
                segments.append(cur)
                cur = None
            if cur is None:
                cur = {"start": start, "end": end, "text": token}
            else:
                cur["end"] = end
                cur["text"] += " " + token
            if token[-1] in ".!?؟…":
                segments.append(cur)
                cur = None
        if cur:
            segments.append(cur)
        return segments

    def _srt_timestamp_to_seconds(self, value: str) -> float:
        value = value.strip().replace(",", ".")
        hh, mm, ss = value.split(":")
        return int(hh) * 3600 + int(mm) * 60 + float(ss)

    def _parse_srt_segments(self, srt_text: str):
        segments = []
        blocks = re.split(r"\r?\n\r?\n+", (srt_text or "").strip())
        for block in blocks:
            lines = [ln.strip().lstrip("\ufeff") for ln in block.splitlines() if ln.strip()]
            if not lines:
                continue

            # Optional cue index line.
            if re.fullmatch(r"\d+", lines[0]):
                lines = lines[1:]
            if not lines or "-->" not in lines[0]:
                continue

            timing = lines[0]
            left, right = timing.split("-->", 1)
            start_token = left.strip().split()[0]
            end_token = right.strip().split()[0]
            try:
                start = self._srt_timestamp_to_seconds(start_token)
                end = self._srt_timestamp_to_seconds(end_token)
            except Exception:
                continue

            text = " ".join(lines[1:]).strip()
            if not text:
                continue
            segments.append({"start": start, "end": end, "text": text})
        return segments

    _STT_PROVIDER_ENDPOINTS = {
        "openai": "https://api.openai.com/v1",
        "avalai": "https://api.avalai.ir/v1",
        "openrouter": "https://openrouter.ai/api/v1",
    }

    _STT_MODEL_KEYS = ("whisper", "scribe", "transcribe")
    _ENDPOINT_PATH_SUFFIXES = ("/audio/transcriptions", "/chat/completions")
    # Timestamp model per STT provider when VERSLINE_TRANSCRIPTION_TIMESTAMP_MODEL is not set; others use its default.
    # ElevenLabs Scribe on OpenRouter returns word-level times.
    _DEFAULT_TIMESTAMP_MODELS = {"openrouter": "elevenlabs/scribe-v2"}

    def _stt_provider_name(self) -> str:
        """The provider timestamp requests go to: the STT provider setting, else the LLM provider."""
        return self._normalize_provider(settings.transcription.timestamp_provider) or self._resolve_provider_name()

    def default_timestamp_model(self) -> str:
        """The configured timestamp model, or (when none is configured) the best default for the STT provider."""
        t = settings.transcription
        if "timestamp_model" in t.model_fields_set:
            return t.timestamp_model
        return self._DEFAULT_TIMESTAMP_MODELS.get(self._stt_provider_name(), t.timestamp_model)

    @classmethod
    def _strip_endpoint_path(cls, endpoint: str | None) -> str | None:
        """Reduce a full request URL (…/audio/transcriptions) to the base URL the API clients expect."""
        value = (endpoint or "").strip().rstrip("/")
        for suffix in cls._ENDPOINT_PATH_SUFFIXES:
            if value.lower().endswith(suffix):
                value = value[: -len(suffix)].rstrip("/")
                break
        return value or None

    def _uses_stt_api(self, provider: str, model_name: str) -> bool:
        """True when the main transcription must go to /audio/transcriptions instead of chat/completions."""
        if provider == "gemini":
            return False
        endpoint = (settings.llm.api_endpoint or "").strip().rstrip("/").lower()
        if endpoint.endswith("/audio/transcriptions"):
            return True
        name = (model_name or "").lower().rsplit("/", 1)[-1]
        return any(key in name for key in self._STT_MODEL_KEYS)

    def _llm_stt_config(self, provider: str) -> dict:
        """STT settings for the main transcription: the LLM endpoint/key/proxy, language from the STT settings."""
        llm = settings.llm
        endpoint = self._STT_PROVIDER_ENDPOINTS.get(provider) if provider == "openrouter" else None
        endpoint = endpoint or self._strip_endpoint_path(llm.api_endpoint) or self._STT_PROVIDER_ENDPOINTS.get(provider)
        return {
            "endpoint": (endpoint or "https://api.openai.com/v1").rstrip("/"),
            "api_key": llm.api_key or os.getenv("OPENAI_API_KEY"),
            "proxy": llm.proxy,
            "language": (settings.transcription.timestamp_language or "").strip() or None,
        }

    def _resolve_stt_config(self) -> dict:
        """Resolve STT endpoint/key/proxy/language; each STT setting falls back to the LLM one."""
        t = settings.transcription
        llm = settings.llm
        provider = (t.timestamp_provider or "").strip().lower()
        if provider:
            endpoint = t.timestamp_api_endpoint or self._STT_PROVIDER_ENDPOINTS.get(provider)
            if not endpoint and provider in ("openaicompatible", "custom"):
                endpoint = llm.api_endpoint
        else:
            # An OpenRouter/OpenAI LLM without an explicit endpoint still has a known STT endpoint.
            endpoint = (t.timestamp_api_endpoint or self._strip_endpoint_path(llm.api_endpoint)
                        or self._STT_PROVIDER_ENDPOINTS.get(self._resolve_provider_name()))
        return {
            "endpoint": (endpoint or "https://api.avalai.ir/v1").rstrip("/"),
            "api_key": t.timestamp_api_key or llm.api_key,
            "proxy": t.timestamp_proxy or llm.proxy,
            "language": (t.timestamp_language or "").strip() or None,
        }

    def _post_stt_request(self, url: str, api_key: str | None, audio_path: str, data_params: dict, timeout_seconds: int, proxy: str | None = None):
        import requests
        mime = mimetypes.guess_type(audio_path)[0] or "audio/mpeg"
        data_params = {k: v for k, v in data_params.items() if v is not None}
        with open(audio_path, "rb") as f:
            return requests.post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": (Path(audio_path).name, f, mime)},
                data=data_params,
                timeout=timeout_seconds,
                proxies={"http": proxy, "https": proxy} if proxy else None,
            )

    def _post_stt_logged(self, label: str, url: str, api_key: str | None, audio_path: str, data_params: dict, timeout_seconds: int, proxy: str | None = None, net_attempts: int = 2):
        """POST to the STT endpoint with timing logs; retries only on timeout/connection errors."""
        import requests
        size_mb = os.path.getsize(audio_path) / 1e6
        shown = {k: v for k, v in data_params.items() if v is not None}
        last_exc = None
        for n in range(1, net_attempts + 1):
            logger.info(
                f"🌐 STT [{label}] attempt {n}/{net_attempts}: POST {url} file={Path(audio_path).name} "
                f"({size_mb:.1f} MB) timeout={timeout_seconds}s proxy={'yes' if proxy else 'no'} params={shown}"
            )
            t0 = time.monotonic()
            try:
                resp = self._post_stt_request(url, api_key, audio_path, data_params, timeout_seconds, proxy=proxy)
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
                last_exc = e
                logger.warning(f"🌐 STT [{label}] attempt {n} network error after {time.monotonic() - t0:.1f}s: {type(e).__name__}: {e}")
                continue
            logger.info(
                f"🌐 STT [{label}] HTTP {resp.status_code} in {time.monotonic() - t0:.1f}s, "
                f"content-type={resp.headers.get('content-type')}, body={len(getattr(resp, 'content', None) or resp.text or '')} bytes"
            )
            return resp
        raise last_exc

    def transcribe_chunk_via_stt_api(self, model_name: str, audio_path: str, max_retries: int = 2, with_timestamps: bool = False, stt: dict | None = None):
        """Transcribe using the /v1/audio/transcriptions endpoint (STT API).
        If with_timestamps=True, tries native timestamps first, falls back to chunk-based."""
        stt = stt or self._resolve_stt_config()
        api_key = stt["api_key"]
        timestamp_proxy = stt["proxy"]
        timestamp_language = stt["language"]
        url = f"{stt['endpoint']}/audio/transcriptions"
        timeout_seconds = max(10, int(getattr(settings.transcription, "timestamp_timeout_seconds", 120) or 120))

        for attempt in range(max_retries):
            try:
                if with_timestamps:
                    verbose_error = None
                    # OpenRouter only supports json/verbose_json, so srt can't rescue a failed verbose_json.
                    no_srt = "openrouter.ai" in url
                    try:
                        verbose_params = {
                            "model": model_name,
                            "language": timestamp_language,
                            "response_format": "verbose_json",
                            "timestamp_granularities[]": ["word", "segment"],
                        }
                        verbose_resp = self._post_stt_logged(
                            "verbose_json", url, api_key, audio_path, verbose_params, timeout_seconds,
                            proxy=timestamp_proxy, net_attempts=2 if no_srt else 1,
                        )
                        if verbose_resp.status_code == 200:
                            data = verbose_resp.json()
                            logger.info(
                                f"📋 verbose_json keys={sorted(data.keys())} raw_segments={len(data.get('segments') or [])} "
                                f"raw_words={len(data.get('words') or [])} duration={data.get('duration')} language={data.get('language')}"
                            )
                            segments = self._normalize_native_segments(data.get("segments"))
                            stt_words = [
                                w for w in (data.get("words") or [])
                                if isinstance(w, dict) and (w.get("type") or "word") == "word"
                            ]
                            # True when the model itself segmented the audio (not rebuilt from words).
                            segments_native = bool(segments) and not self._is_degenerate_segments(segments)
                            if not segments_native:
                                # Some providers (e.g. OpenRouter/ElevenLabs Scribe) return one
                                # giant segment but real word-level timestamps.
                                word_segments = self._words_to_segments(data.get("words"))
                                if word_segments:
                                    segments = word_segments
                            if segments and self._is_degenerate_segments(segments):
                                logger.info("⚠️ verbose_json returned a single long segment (no real segmentation), trying srt fallback")
                            elif segments:
                                logger.info(
                                    f"✅ Native timestamps (verbose_json): {len(segments)} segments, duration={data.get('duration')}s"
                                )
                                return {
                                    "text": str(data.get("text", "")).strip(),
                                    "segments": segments,
                                    "duration": data.get("duration"),
                                    "language": data.get("language"),
                                    "words": stt_words,
                                    "segments_native": segments_native,
                                    "source": "api_native_verbose_json",
                                }
                            else:
                                logger.info("⚠️ verbose_json returned no usable segments, trying srt fallback")
                        else:
                            verbose_error = RuntimeError(
                                f"verbose_json HTTP {verbose_resp.status_code}: {verbose_resp.text[:200]}"
                            )
                            logger.warning(f"{verbose_error}; trying srt fallback")
                    except Exception as e:
                        import requests
                        if no_srt and isinstance(e, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
                            raise RuntimeError(
                                f"verbose_json failed (timeout={timeout_seconds}s; consider raising "
                                f"VERSLINE_TRANSCRIPTION_TIMESTAMP_TIMEOUT_SECONDS): {type(e).__name__}: {e}"
                            ) from e
                        verbose_error = e
                        logger.warning(f"verbose_json request failed: {e}; trying srt fallback")

                    srt_params = {
                        "model": model_name,
                        "language": timestamp_language,
                        "response_format": "srt",
                    }
                    try:
                        srt_resp = self._post_stt_logged(
                            "srt", url, api_key, audio_path, srt_params, timeout_seconds, proxy=timestamp_proxy
                        )
                    except Exception as srt_error:
                        if verbose_error is not None:
                            raise RuntimeError(
                                f"verbose_json failed: {verbose_error}; srt fallback failed: {srt_error}"
                            ) from srt_error
                        raise

                    if srt_resp.status_code != 200:
                        msg = f"srt HTTP {srt_resp.status_code}: {srt_resp.text[:200]}"
                        if verbose_error is not None:
                            msg = f"verbose_json failed: {verbose_error}; {msg}"
                        raise RuntimeError(msg)

                    srt_segments = self._parse_srt_segments(srt_resp.text)
                    if srt_segments and self._is_degenerate_segments(srt_segments):
                        logger.info("⚠️ srt returned a single long segment (no real segmentation)")
                        return {"text": " ".join(seg["text"] for seg in srt_segments).strip(), "segments": None, "source": "api_text_only"}
                    if srt_segments:
                        logger.info(f"✅ Native timestamps (srt): {len(srt_segments)} segments")
                        return {
                            "text": " ".join(seg["text"] for seg in srt_segments).strip(),
                            "segments": srt_segments,
                            "duration": srt_segments[-1]["end"],
                            "language": timestamp_language,
                            "source": "api_native_srt",
                        }

                    logger.info("⚠️ srt fallback returned no parseable segments")
                    return {"text": (srt_resp.text or "").strip(), "segments": None, "source": "api_text_only"}

                data_params = {"model": model_name, "language": timestamp_language}
                resp = self._post_stt_request(
                    url, api_key, audio_path, data_params, timeout_seconds, proxy=timestamp_proxy
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")

                content_type = (resp.headers.get("content-type") or "").lower()
                if "application/json" in content_type:
                    data = resp.json()
                    return str(data.get("text", "")).strip()
                return (resp.text or "").strip()
            except Exception as e:
                if attempt < max_retries - 1:
                    time.sleep((attempt + 1) * 3)
                else:
                    raise
        return ""

    def transcribe_audio_chunk_by_openaicompatible(self, client, model_name, audio_path, prompt, provider="openai", mode="input_audio"):
        # Implementation of OpenAI Audio/Multimodal
        # ... (Refer to old code logic)
        try:
            ext = Path(audio_path).suffix.lower().lstrip(".") or "wav"
            mime = f"audio/{'wav' if ext not in ('mp3', 'm4a', 'ogg', 'webm') else ext}"
            audio_bytes = Path(audio_path).read_bytes()
            b64 = base64.b64encode(audio_bytes).decode("ascii")
            
            sys_prompt = prompt or "Transcribe audio."
            user_msg = "Please transcribe this audio."
            
            # Simplified "input_audio" structure for GPT-4o-audio
            messages = [
                {"role": "system", "content": sys_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_msg},
                        {
                            "type": "input_audio",
                            "input_audio": {
                                "data": b64,
                                "format": ext if ext in ("wav", "mp3") else "wav" 
                            }
                        }
                    ]
                }
            ]
            
            is_avalai = (
                provider == "avalai"
                or (hasattr(client, "base_url") and ("avalai.ir" in str(client.base_url) or "avalapis.ir" in str(client.base_url)))
            )

            create_kwargs = {
                "model": model_name,
                "messages": messages,
            }
            if is_avalai:
                avalai_extra_body = self._build_avalai_extra_body(model_name)
                if avalai_extra_body:
                    create_kwargs["extra_body"] = avalai_extra_body
            
            if is_avalai and hasattr(client.chat.completions, 'with_raw_response'):
                response_raw = client.chat.completions.with_raw_response.create(**create_kwargs)
                request_id = response_raw.headers.get("x-request-id")
                if request_id:
                    self.tracker.add_avalai_request(request_id)
                completion = response_raw.parse()
            else:
                completion = client.chat.completions.create(**create_kwargs)
            
            if completion.usage:
                track_openai_usage(self.tracker, completion.usage)

            choices = getattr(completion, "choices", None)
            if not choices:
                # OpenRouter may return HTTP 200 with an error payload (e.g. upstream
                # failure / flex-tier capacity) and no `choices`.
                err = getattr(completion, "error", None)
                if err is None:
                    err = (getattr(completion, "model_extra", None) or {}).get("error")
                err_text = str(err or completion)
                if _is_content_block(err_text):
                    raise ContentBlockedError(
                        f"Request blocked by provider content policy (retrying will not help): {err_text}"
                    )
                raise RuntimeError(f"Provider returned no choices: {err_text}")
            content = choices[0].message.content
            finish = _enum_name(getattr(choices[0], "finish_reason", None))
            if finish in _BLOCK_FINISH_REASONS and not (content and content.strip()):
                raise ContentBlockedError(
                    f"Response blocked by provider content policy (finish_reason={finish})"
                )
            if content is None:
                raise RuntimeError(
                    f"Provider returned empty content (finish_reason={choices[0].finish_reason})"
                )
            return content
        except ContentBlockedError as e:
            logger.error(f"{e} (endpoint={getattr(client, 'base_url', 'unknown')}, model={model_name})")
            raise
        except Exception as e:
            endpoint = getattr(client, "base_url", "unknown")
            detail = _provider_error_detail(e)
            logger.error(
                f"API call failed — {type(e).__name__}: {e}{detail} "
                f"(endpoint={endpoint}, model={model_name})"
            )
            if _is_content_block(f"{e}{detail}") or _is_content_block(getattr(e, "body", None)):
                raise ContentBlockedError(
                    f"Request blocked by provider content policy (retrying will not help): {e}{detail}"
                ) from e
            raise

    def _native_timestamps_chunked(self, tm: str, file_path: str, ts_dir: Path, chunk_sec: int = 600, force: bool = False):
        """Run the native STT timestamp API on fixed-length slices and stitch results with time offsets.

        Uploading a multi-hundred-MB file in one request times out; slices stay small and each
        result is cached in ts_dir so a failed run resumes where it stopped.
        """
        import json
        import shutil
        slices_dir = ts_dir / "native_slices"
        cache_dir = ts_dir / "native_cache"
        if force:
            shutil.rmtree(slices_dir, ignore_errors=True)
            shutil.rmtree(cache_dir, ignore_errors=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        existing = media.usable_cached_chunks(sorted(slices_dir.glob("chunk_*.*"))) if slices_dir.exists() else []
        slices = [str(p) for p in existing] or media.split_audio_with_ffmpeg(file_path, chunk_sec, 0, str(slices_dir))
        if not slices:
            raise RuntimeError("Could not split audio for native timestamping")

        segments, words, native_flags = [], [], []
        language = None
        for i, sp in enumerate(slices):
            offset = i * chunk_sec
            cache_file = cache_dir / f"{i:03d}.json"
            if cache_file.exists():
                logger.info(f"📂 [{i+1}/{len(slices)}] native timestamps cached")
                res = json.loads(cache_file.read_text(encoding="utf-8"))
            else:
                logger.info(f"⏱ [{i+1}/{len(slices)}] native timestamps for {Path(sp).name} (offset {offset}s)")
                res = self.transcribe_chunk_via_stt_api(tm, sp, max_retries=2, with_timestamps=True)
                if not isinstance(res, dict) or not str(res.get("source", "")).startswith("api_native"):
                    raise RuntimeError(f"Native timestamps unavailable for slice {i+1}/{len(slices)}")
                cache_file.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
            for sg in res["segments"]:
                segments.append({**sg, "start": sg["start"] + offset, "end": sg["end"] + offset})
            for w in res.get("words") or []:
                words.append({**w, "start": float(w["start"]) + offset, "end": float(w["end"]) + offset})
            native_flags.append(res.get("segments_native", True))
            language = language or res.get("language")

        return {
            "text": " ".join(sg["text"] for sg in segments),
            "segments": segments,
            "words": words,
            "duration": (media.get_audio_duration(file_path) or (segments[-1]["end"] if segments else None)),
            "language": language,
            "segments_native": all(native_flags),
            "source": "api_native_verbose_json",
        }

    def process_file(self, file_path: str, chunk_length=900, overlap=180, progress_callback=None, force=False, timestamped: bool = False, timestamp_model: str | None = None, chunk_minutes: int | None = None, native_timestamps_only: bool = False, reuse_transcript: bool = False, force_timestamps: bool = False, skip_blocked: bool = False, compress_kbps: int | None = None, keep_native_segments: bool = False):
        """Transcribe audio file. If timestamped=True, also produce timestamp-aligned segments.
        
        Returns:
            If timestamped=False: str (the full transcription text)
            If timestamped=True: dict with {text, segments} where segments is list of {start, end, text}
        
        native_timestamps_only disables chunk-based fallback. TinyASR always supplies native
        word times. keep_native_segments preserves the spoken phrases for navigation.
        """
        if tinyasr.is_model(tinyasr.audio_model()):
            self.skipped_ranges = []
            result = tinyasr.transcribe(file_path, force=(force or force_timestamps) and not reuse_transcript,
                                        progress_callback=progress_callback, reuse_only=reuse_transcript)
            return result if timestamped else result["text"]

        # --- Phase 1: Primary transcription with main model ---
        full_text = self._process_file_internal(file_path, chunk_length, overlap, progress_callback, force, reuse_only=reuse_transcript, skip_blocked=skip_blocked, compress_kbps=compress_kbps)
        
        if not timestamped:
            return full_text
        
        return self.timestamp_text(file_path, full_text, progress_callback=progress_callback,
                                   timestamp_model=timestamp_model, native_timestamps_only=native_timestamps_only,
                                   force=force or force_timestamps, keep_native_segments=keep_native_segments)

    def timestamp_text(self, file_path: str, full_text: str, *, progress_callback=None, timestamp_model=None,
                       native_timestamps_only=False, force=False, keep_native_segments=False):
        """Align an existing transcript without running or changing the main transcription."""

        tm = timestamp_model or self.default_timestamp_model()
        if tinyasr.is_model(tm) or tinyasr.is_model(tinyasr.audio_model()):
            from versline.utils.common import align_words_to_good_text

            data = tinyasr.transcribe(file_path, force=force, progress_callback=progress_callback)
            if not keep_native_segments and full_text != data["text"]:
                segments = align_words_to_good_text(full_text, data["words"], total_duration=data["native_duration"])
                if not segments:
                    raise RuntimeError("Cannot align the supplied text to TinyASR words")
                data = {**data, "segments": segments, "segments_count": len(segments)}
            return {**data, "text": full_text}

        if harnesses.active("audio") and not settings.transcription.timestamp_provider:
            if not native_timestamps_only:
                from versline.services.transcript_cache import approximate_segments

                duration = media.get_audio_duration(str(file_path))
                logger.warning("No explicit STT provider. Estimating times from text position.")
                return {"text": full_text, "segments": approximate_segments(full_text, duration),
                        "timestamp_method": "approximate", "approximate": True, "native_duration": duration}
            raise harnesses.HarnessError(
                "Native timestamps require an explicit --timestamp-provider and STT credentials. "
                "Use plain transcription or an existing timed transcript otherwise."
            )

        ts_chunk_sec = 30
        ts_overlap = 3
        
        use_stt = any(k in tm.lower() for k in ('whisper', 'transcribe', 'groq', 'scribe', 'asr'))
        logger.info(f"⏱️ Timestamped: model={tm}, method={'STT' if use_stt else 'LLM'}")
        if progress_callback:
            progress_callback(0, 1, "⏱️ Timestamp annotation...")
        
        from versline.utils.common import align_cheap_to_good_text, align_words_to_good_text
        ts_dir = _work_dir_for(file_path) / "timestamp_chunks"
        ts_dir.mkdir(parents=True, exist_ok=True)
        
        # Strategy 1: Try native segmentation via STT API with verbose_json
        if use_stt:
            logger.info("🔍 Trying native timestamp API (verbose_json + timestamp_granularities)...")
            try:
                native_result = self._native_timestamps_chunked(
                    tm, file_path, ts_dir, force=force
                )
                source = str(native_result.get("source", "")) if isinstance(native_result, dict) else ""
                if isinstance(native_result, dict) and source.startswith("api_native"):
                    # Native timestamps available — use them directly
                    api_segments = native_result["segments"]
                    logger.info(f"✅ Using native segments: {len(api_segments)} segments")
                    # Align good text with native segments
                    # Segments from the model itself take priority; word-level alignment is used
                    # when the model returned no real segments (segments rebuilt from words).
                    def _align_by_segments():
                        api_chunks = [(s["start"], s["end"], s["text"]) for s in api_segments]
                        return align_cheap_to_good_text(full_text, api_chunks)

                    def _align_by_words():
                        if not native_result.get("words"):
                            return []
                        return align_words_to_good_text(
                            full_text, native_result["words"], total_duration=native_result.get("duration")
                        )

                    if keep_native_segments:
                        # For navigation, retain the exact pairing of speech with native timestamps.
                        # The full edited text is still available separately in result["text"].
                        order = [("native segments", lambda: api_segments)]
                    elif native_result.get("segments_native", True):
                        order = [("segments", _align_by_segments), ("words", _align_by_words)]
                    else:
                        order = [("words", _align_by_words), ("segments", _align_by_segments)]
                    segments = []
                    for name, align in order:
                        segments = align()
                        if segments:
                            logger.info(f"🧩 Aligned good text using model {name}: {len(segments)} segments")
                            break
                    result = {
                        "text": full_text,
                        "segments": segments,
                        "segments_count": len(segments),
                        "timestamp_method": source or "api_native",
                        "native_duration": native_result.get("duration"),
                        "native_language": native_result.get("language"),
                        # raw STT words (spoken text, absolute times), e.g. for word-by-word captions
                        "words": native_result.get("words") or [],
                    }
                    if progress_callback:
                        progress_callback(1, 1, f"✅ Native timestamp: {len(segments)} segments")
                    return result
                else:
                    if native_timestamps_only:
                        raise RuntimeError("Native timestamps not available and native_timestamps_only is set")
                    logger.info("⚠️ Native timestamps not available, using chunk-based fallback")
            except Exception as e:
                if native_timestamps_only:
                    raise RuntimeError(f"Native timestamp API failed: {e}") from e
                logger.warning(f"Native timestamp attempt failed: {e}, using chunk-based fallback")
        
        # Strategy 2: Chunk-based timestamping (fallback)
        if native_timestamps_only:
            raise RuntimeError("native_timestamps_only is set but chunk-based fallback was reached (model not recognized as STT)")
        chunks = media.split_audio_with_ffmpeg(file_path, ts_chunk_sec, ts_overlap, str(ts_dir))
        logger.info(f"📦 {len(chunks)} timestamp chunks created (chunk-based)")
        
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import threading
        
        results = {}
        lock = threading.Lock()
        completed = 0
        
        def transcribe_one(i, chunk_path):
            nonlocal completed
            start_sec = i * (ts_chunk_sec - ts_overlap)
            end_sec = start_sec + ts_chunk_sec
            try:
                if use_stt:
                    text = self.transcribe_chunk_via_stt_api(tm, chunk_path, max_retries=2)
                else:
                    prompt = "Transcribe this short audio clip literally in Persian. Only output spoken words."
                    text = self.transcribe_chunk_with_retry(tm, chunk_path, prompt, max_retries=2)
                text = (text or "").strip()
                with lock:
                    completed += 1
                    if progress_callback and completed % 10 == 0:
                        progress_callback(completed, len(chunks), f"⏱️ {completed}/{len(chunks)}")
                return i, start_sec, end_sec, text
            except Exception as e:
                logger.error(f"Timestamp chunk {i} failed: {e}")
                with lock:
                    completed += 1
                return i, start_sec, end_sec, ""
        
        if not chunks:
            raise RuntimeError("No audio chunks available for timestamping")
        max_w = min(len(chunks), 16)
        with ThreadPoolExecutor(max_workers=max_w) as ex:
            futures = {ex.submit(transcribe_one, i, p): i for i, p in enumerate(chunks)}
            for future in as_completed(futures):
                i, start_sec, end_sec, text = future.result()
                if text:
                    results[i] = (start_sec, end_sec, text)
        
        logger.info(f"✅ {len(results)}/{len(chunks)} timestamp chunks transcribed")
        
        sorted_chunks = [(start, end, text) for i, (start, end, text) in sorted(results.items())]
        segments = align_cheap_to_good_text(full_text, sorted_chunks)
        
        result = {
            "text": full_text,
            "segments": segments,
            "segments_count": len(segments),
            "timestamp_method": "chunk_based",
        }
        if progress_callback:
            progress_callback(1, 1, f"✅ Chunk-based timestamp: {len(segments)} segments")
        return result

    def _process_file_internal(self, file_path, chunk_length, overlap, progress_callback, force, reuse_only=False, skip_blocked=False, compress_kbps=None):
        """Internal: the original process_file logic, returning plain text."""
        import shutil
        self.skipped_ranges = []
        file_path = str(Path(file_path).resolve())
        work_dir = _work_dir_for(file_path)
        work_dir.mkdir(parents=True, exist_ok=True)
        temp_dir = work_dir / "temp_chunks"
        progress_file = work_dir / "progress.json"
        if harnesses.active("audio"):
            media_key = f"{chunk_length}-{overlap}-{compress_kbps or 0}"
            temp_dir = work_dir / f"temp_chunks-{media_key}"
            signature = [settings.llm.label("audio"), self.transcription_prompt, self.user_note,
                         media_key, self.json_output]
            key = hashlib.sha256(json.dumps(signature).encode()).hexdigest()[:16]
            progress_file = work_dir / f"progress-{key}.json"

        if reuse_only:
            # --reuse-transcript keeps the cached transcript; --force then only resets the timestamp caches.
            force = False
        if force:
            if progress_file.exists():
                logger.warning("Force mode enabled: Deleting previous progress.")
                try:
                    progress_file.unlink()
                except OSError as e:
                    logger.warning(f"Failed to delete progress file: {e}")
            (work_dir / "compressed.mp3").unlink(missing_ok=True)
            if temp_dir.exists():
                logger.warning("Force mode enabled: Deleting cached audio chunks.")
                try:
                    shutil.rmtree(str(temp_dir))
                except OSError as e:
                    logger.warning(f"Failed to delete temp chunks: {e}")
        
        last_index, transcriptions, _, speaker_samples = self.load_progress(str(progress_file))
        if speaker_samples is None:
            speaker_samples = {}
        skipped = self.load_skipped(str(progress_file)) if last_index > 0 else []

        existing_chunks = media.usable_cached_chunks(sorted(temp_dir.glob("chunk_*.*"))) if temp_dir.exists() else []
        if existing_chunks:
            logger.info(f"📂 Using {len(existing_chunks)} cached audio chunks (skipping re-split).")
            chunks = [str(p) for p in existing_chunks]
        else:
            split_source = file_path
            if compress_kbps:
                split_source = str(work_dir / "compressed.mp3")
                if not Path(split_source).exists():
                    logger.info(f"🗜️ Compressing audio to mono {compress_kbps}k before splitting…")
                    media.extract_audio(file_path, split_source, bitrate=f"{compress_kbps}k")
            chunks = media.split_audio_with_ffmpeg(
                split_source, chunk_length, overlap, str(temp_dir)
            )
        
        total_chunks = len(chunks)
        if reuse_only:
            if not transcriptions or last_index < total_chunks:
                raise RuntimeError(
                    f"--reuse-transcript: cached transcript is incomplete ({last_index}/{total_chunks} chunks) "
                    f"in {progress_file}; run without --reuse-transcript to finish it"
                )
            logger.info(f"♻️ Reusing cached transcript ({total_chunks} chunks), skipping main transcription.")
            blocks = transcriptions[:]
            self.skipped_ranges = self._missing_ranges(skipped, total_chunks, chunk_length, overlap)
            self._fix_placeholders(blocks, skipped, self.skipped_ranges)
            return self.merge_transcriptions([b for b in blocks if b], overlap)
        if progress_callback:
            progress_callback(0, total_chunks, "Starting transcription...")
        
        if last_index > 0:
            logger.info(f"▶ Resuming from chunk {last_index + 1}/{total_chunks} ({last_index} already done).")
            if progress_callback:
                progress_callback(last_index, total_chunks, f"Resuming from chunk {last_index+1}/{total_chunks}…")
            
        final_text_blocks = transcriptions[:]
        
        for i, chunk_path in enumerate(chunks):
            if i < last_index:
                continue
                
            chunk_name = Path(chunk_path).name
            logger.info(f"[{i+1}/{total_chunks}] Transcribing {chunk_name}…")
            if progress_callback:
                progress_callback(i, total_chunks, f"Transcribing chunk {i+1}/{total_chunks}...")
            
            current_prompt = self.build_prompt_with_context(
                self.transcription_prompt, i, speaker_samples
            )
            
            model = settings.llm.model
            try:
                text = self.transcribe_chunk_with_retry(model, chunk_path, current_prompt)
            except ContentBlockedError as e:
                text, record = self._transcribe_blocked_chunk(
                    e, i, total_chunks, chunk_path, current_prompt, chunk_length, overlap, skip_blocked
                )
                if record:
                    skipped.append(record)
            
            new_speakers = self.extract_speaker_samples(text)
            speaker_samples.update(new_speakers)
            
            final_text_blocks.append(text)
            
            self.save_progress(str(progress_file), i + 1, final_text_blocks, speaker_samples=speaker_samples, skipped=skipped)
            if progress_callback:
                progress_callback(i + 1, total_chunks, f"Completed chunk {i+1}")
            
        self.skipped_ranges = self._missing_ranges(skipped, total_chunks, chunk_length, overlap)
        self._fix_placeholders(final_text_blocks, skipped, self.skipped_ranges)
        full_text = self.merge_transcriptions([b for b in final_text_blocks if b], overlap)
        return full_text

    @staticmethod
    def _missing_ranges(skipped: list, total_chunks: int, chunk_length: int, overlap: int) -> list[dict]:
        """Turn skipped-chunk records into the time ranges that are really missing from the transcript."""
        if not skipped:
            return []
        step = max(1, chunk_length - overlap)
        by_index = {r["index"]: r for r in skipped}
        chunks = [
            {"start": by_index[i]["start"], "end": by_index[i]["end"], "ok": False} if i in by_index
            else {"start": i * step, "end": i * step + chunk_length, "ok": True}
            for i in range(total_chunks)
        ]
        gaps = uncovered_ranges(chunks) or [(r["start"], r["end"]) for r in skipped]
        ranges = []
        for start, end in gaps:
            touching = [r for r in skipped if r["start"] < end and r["end"] > start]
            models = []
            for r in touching:
                models.extend(m for m in r.get("models", []) if m not in models)
            ranges.append({
                "start": start,
                "end": end,
                "start_label": format_clock(start),
                "end_label": format_clock(end),
                "chunks": [r["index"] + 1 for r in touching],
                "models": models,
                "reason": touching[0].get("reason", "") if touching else "",
            })
        return ranges

    def _clean_json_block(self, text):
        """Attempts to clean markdown code blocks from JSON string."""
        text = text.strip()
        if text.startswith("```json"):
            text = text[7:]
        elif text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]
        return text.strip()
        
    def _merge_json_blocks(self, blocks):
        """Merges multiple JSON transcription blocks into one valid JSON object."""
        full_text = ""
        all_segments = []
        base_meta = {}
        
        for i, block_str in enumerate(blocks):
            try:
                clean_str = self._clean_json_block(block_str)
                data = json.loads(clean_str)
                
                if i == 0:
                    base_meta = data.get("meta", {})
                
                # Append text
                chunk_text = data.get("text", "")
                if full_text and chunk_text:
                    # heuristic: add space if missing
                    if not full_text.endswith(" ") and not chunk_text.startswith(" "):
                         full_text += " "
                full_text += chunk_text
                
                # Append segments
                # Note: This basic merge does NOT correct timestamps or IDs from chunks.
                # It simply aggregates them to produce valid JSON syntax.
                segs = data.get("segments", [])
                all_segments.extend(segs)
            except json.JSONDecodeError as e:
                logger.warning(f"Failed to parse JSON chunk {i}: {e}")
                # Fallback: append raw text to full_text to avoid data loss
                full_text += f"\n[JSON PARSE ERROR IN CHUNK {i}]\n"
                
        merged = {
            "meta": base_meta,
            "text": full_text,
            "segments": all_segments
        }
        return json.dumps(merged, ensure_ascii=False, indent=2)

    def merge_transcriptions(self, blocks, overlap_sec):
        # Naive merge or smart overlap merge
        # For simplicity, using simple join for now as smart overlap requires text analysis
        # But we have `find_best_text_overlap_point`
        
        if not blocks:
            return ""
        
        # Check for JSON format in first block to determine strategy
        try:
            first_clean = self._clean_json_block(blocks[0])
            first_json = json.loads(first_clean)
            if isinstance(first_json, dict) and ("segments" in first_json or "text" in first_json):
                logger.info("Detected JSON output, using JSON merge strategy.")
                return self._merge_json_blocks(blocks)
        except (json.JSONDecodeError, TypeError, ValueError):
            # Not JSON, proceed with text merge
            pass

        if len(blocks) == 1:
            return blocks[0]
            
        merged = blocks[0]
        # In this simplified flow, I'm just joining with newline for now because 
        # accurate overlap merging without the full timestamp logic (which was implicit or complex) might fail.
        # But wait, `find_best_text_overlap_point` was designed for this.
        
        # The overlap in audio is `overlap_sec`. The text overlap corresponds roughly to spoken words in that duration.
        # Let's try to use it.
        
        for i in range(1, len(blocks)):
            prev = merged
            curr = blocks[i]
            # Try to merge end of prev with start of curr
            # We don't know exact char length correlation to `overlap_sec`
            # But the function scans for match.
            merged, _ = find_best_text_overlap_point(prev, curr)
            # wait, `find_best_text_overlap_point` returns `text1_part, text2_part` to be joined?
            # My implementation: return text1[:start_in_text1 + match.size], text2[end_in_text2:]
            # So:
            p1, p2 = find_best_text_overlap_point(prev, curr)
            merged = p1 + p2
            
        return merged
