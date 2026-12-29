from http import client
import os
import time
import json
from typing import Optional, List, Dict, Any, Tuple
from loguru import logger
from versline.services import harnesses
from versline.core.constants import configured_max_retries
import openai
from pydantic import BaseModel


class AIResponseParseError(RuntimeError):
    """Raised when an LLM response cannot be parsed as the expected JSON payload."""


class MissingAPIKeyError(RuntimeError):
    """Raised when no API key is configured for the LLM provider (retrying will not help)."""


# Env vars the provider SDKs read on their own when no api_key is passed
_SDK_KEY_ENV_VARS = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openai": ("OPENAI_API_KEY",),
}


def require_api_key(llm_settings, sdk: Optional[str] = None) -> None:
    """Raise MissingAPIKeyError with setup instructions when no API key is available."""
    provider = getattr(llm_settings, "provider", None) or ""
    if sdk is None:
        sdk = "gemini" if provider.lower() in ("google", "gemini") else "openai"
    if getattr(llm_settings, "api_key", None) or any(os.getenv(v) for v in _SDK_KEY_ENV_VARS.get(sdk, ())):
        return
    provider = provider or sdk
    raise MissingAPIKeyError(
        f"No API key configured for provider '{provider}'. "
        "Run `versline init` to save your key, pass --api-key, or set VERSLINE_LLM_API_KEY. "
        "Check what is saved with `versline config`."
    )

try:
    from .pricing import TokenTracker
except ImportError:
    # Fallback to avoid circular import errors at runtime if pricing also imports ai
    class TokenTracker:
        def __init__(self): 
            self.total_input_tokens = 0
            self.total_output_tokens = 0
            self.total_cost_usd = 0.0
            self.avalai_request_ids = []
        def add_usage(self, i, o, c=0.0, cached_tokens=0): 
            self.total_input_tokens += i
            self.total_output_tokens += o
            self.total_cost_usd += c
        def add_avalai_request(self, r): 
            self.avalai_request_ids.append(r)

class LLMSettings(BaseModel):
    provider: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    api_endpoint: Optional[str] = None
    proxy: Optional[str] = None

def configure_gemini(llm_settings):
    """Configure Gemini API client with defined settings."""
    require_api_key(llm_settings, "gemini")
    try:
        from google import genai
        
        if llm_settings.api_endpoint:
            client = genai.Client(api_key=llm_settings.api_key,  http_options={"base_url": llm_settings.api_endpoint})
            logger.info("✅ Gemini client configured successfully.")
            logger.info(f"🔧 Using custom endpoint: {llm_settings.api_endpoint}")
        else:
            if llm_settings.proxy:
                os.environ["HTTP_PROXY"] = llm_settings.proxy
                os.environ["HTTPS_PROXY"] = llm_settings.proxy
            client = genai.Client(api_key=llm_settings.api_key)
            logger.info("✅ Gemini client configured successfully.")
        return client
    except Exception as e:
        logger.error(f"❌ Error configuring Gemini client: {e}")
        return None


# ---------------------------------------------------------------------------
# Prompt caching helpers
# ---------------------------------------------------------------------------

def create_gemini_context_cache(
    client,
    model: str,
    document_text: str,
    ttl_seconds: int = 3600,
) -> Optional[str]:
    """Upload *document_text* to a Gemini context cache and return the cache name.

    Returns *None* if context caching is unavailable for the model, the document
    is too small, or any other error occurs — callers should fall back gracefully.
    """
    try:
        from google.genai import types

        cache = client.caches.create(
            model=model,
            config=types.CreateCachedContentConfig(
                contents=[
                    types.Content(
                        role="user",
                        parts=[types.Part(text=document_text)],
                    )
                ],
                ttl=f"{ttl_seconds}s",
            ),
        )
        logger.debug(f"Gemini context cache created: {cache.name}")
        return cache.name
    except Exception as exc:
        logger.debug(f"Gemini context cache creation skipped ({type(exc).__name__}): {exc}")
        return None


def delete_gemini_context_cache(client, cache_name: str) -> None:
    """Delete a Gemini context cache.  Errors are silently ignored."""
    try:
        client.caches.delete(name=cache_name)
        logger.debug(f"Gemini context cache deleted: {cache_name}")
    except Exception as exc:
        logger.debug(f"Failed to delete Gemini cache {cache_name}: {exc}")


def call_gemini_with_cache(
    client,
    model: str,
    cache_name: str,
    prompt: str,
    tracker,
) -> str:
    """Generate text from *prompt* using a pre-created Gemini context cache.

    The cached document content is prepended automatically by the API;
    *prompt* should contain only the new instruction for this call.
    """
    from google.genai import types

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(cached_content=cache_name),
    )
    if response.usage_metadata:
        cached = (
            getattr(response.usage_metadata, "cached_content_token_count", None) or 0
        )
        tracker.add_usage(
            response.usage_metadata.prompt_token_count,
            response.usage_metadata.candidates_token_count,
            cached_tokens=cached,
        )
    return response.text


def _coerce_cost_usd(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        normalized = value.strip().replace("$", "")
        if not normalized:
            return None
        try:
            parsed = float(normalized)
        except ValueError:
            return None
    else:
        return None

    if parsed < 0:
        return None
    return parsed


def extract_openai_usage_cost_usd(usage: Any) -> float:
    if not usage:
        return 0.0

    direct_keys = ("cost", "total_cost", "total_cost_usd", "usd", "usd_cost")
    nested_keys = ("cost_details", "cost_breakdown")

    candidates: List[Any] = []

    for key in direct_keys:
        candidates.append(getattr(usage, key, None))

    usage_as_dict: Dict[str, Any] = usage if isinstance(usage, dict) else {}
    for key in direct_keys:
        candidates.append(usage_as_dict.get(key))

    model_extra = getattr(usage, "model_extra", None)
    if isinstance(model_extra, dict):
        for key in direct_keys:
            candidates.append(model_extra.get(key))
        for nested_key in nested_keys:
            nested = model_extra.get(nested_key)
            if isinstance(nested, dict):
                for key in direct_keys:
                    candidates.append(nested.get(key))

    for nested_key in nested_keys:
        nested = getattr(usage, nested_key, None)
        if isinstance(nested, dict):
            for key in direct_keys:
                candidates.append(nested.get(key))

    for candidate in candidates:
        parsed = _coerce_cost_usd(candidate)
        if parsed is not None:
            return parsed

    return 0.0


def track_openai_usage(tracker: TokenTracker, usage: Any) -> None:
    if not usage:
        return

    cached = (
        getattr(
            getattr(usage, "prompt_tokens_details", None),
            "cached_tokens",
            None,
        )
        or 0
    )

    tracker.add_usage(
        int(getattr(usage, "prompt_tokens", 0) or 0),
        int(getattr(usage, "completion_tokens", 0) or 0),
        cost=extract_openai_usage_cost_usd(usage),
        cached_tokens=int(cached or 0),
    )


def call_openai_with_document_prefix(
    client,
    model: str,
    document_text: str,
    instruction: str,
    tracker,
    is_avalai: bool = False,
) -> str:
    """Call an OpenAI-compatible API with the document in the system message.

    Placing the document as a stable system-message prefix enables automatic
    prompt caching on supported models (gpt-4o, etc.) when the total prompt
    exceeds 1 024 tokens — no extra API calls or setup required.

    Cached-token savings are read from ``usage.prompt_tokens_details`` and
    recorded in *tracker*.
    """
    messages = [
        {"role": "system", "content": document_text},
        {"role": "user", "content": instruction},
    ]

    if is_avalai and hasattr(client.chat.completions, "with_raw_response"):
        raw = client.chat.completions.with_raw_response.create(
            model=model,
            messages=messages,
        )
        request_id = raw.headers.get("x-request-id")
        if request_id:
            tracker.add_avalai_request(request_id)
        completion = raw.parse()
    else:
        completion = client.chat.completions.create(
            model=model,
            messages=messages,
        )

    if completion.usage:
        track_openai_usage(tracker, completion.usage)
    return completion.choices[0].message.content

def _merge_extra_body(user_extra: Dict[str, Any], call_extra: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge the user-supplied extra body with a call's own extra_body (call-specific keys win)."""
    merged = dict(user_extra)
    merged.update(call_extra or {})
    return merged


def apply_extra_body(client, extra_body: Optional[Dict[str, Any]]):
    """Make every chat.completions.create call on *client* send *extra_body*."""
    if not client or not extra_body:
        return client

    def _wrap(target):
        original = target.create

        def create(*args, **kwargs):
            kwargs["extra_body"] = _merge_extra_body(extra_body, kwargs.get("extra_body"))
            return original(*args, **kwargs)

        target.create = create

    completions = client.chat.completions
    _wrap(completions)
    raw_completions = getattr(completions, "with_raw_response", None)
    if raw_completions is not None:
        _wrap(raw_completions)
    logger.info(f"🔧 Extra request body enabled: {json.dumps(extra_body)}")
    return client


def configure_openai(llm_settings):
    """Configure OpenAI API client with defined settings."""
    require_api_key(llm_settings, "openai")
    try:
        from openai import OpenAI
        
        # Configure http client for proxy if needed
        http_client = None
        if llm_settings.proxy:
            import httpx
            http_client = httpx.Client(proxy=llm_settings.proxy)

        if llm_settings.api_endpoint:
            client = OpenAI(
                api_key=llm_settings.api_key, 
                base_url=llm_settings.api_endpoint,
                http_client=http_client
            )
            logger.info(f"🔧 Using custom OpenAI endpoint: {llm_settings.api_endpoint}")
        else:
            client = OpenAI(
                api_key=llm_settings.api_key,
                http_client=http_client
            )
            logger.info("🔧 Using default OpenAI endpoint.")
            
        logger.info("✅ OpenAI client configured successfully.")
        from versline.config import settings as _app_settings
        return apply_extra_body(client, _app_settings.llm.extra_body)
    except Exception as e:
        logger.error(f"❌ Error configuring OpenAI client: {e}")
        return None


def configure_openrouter(llm_settings):
    """Configure an OpenAI-compatible client for OpenRouter."""
    endpoint = llm_settings.api_endpoint or "https://openrouter.ai/api/v1"
    openrouter_settings = LLMSettings(
        provider=getattr(llm_settings, "provider", None),
        model=getattr(llm_settings, "model", None),
        api_key=llm_settings.api_key,
        api_endpoint=endpoint,
        proxy=llm_settings.proxy,
    )
    return configure_openai(openrouter_settings)

class AIClient:
    def __init__(
        self,
        provider: str,
        model: str,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        proxy_url: Optional[str] = None,
    ):
        self.provider = provider.lower() if provider else "openai"
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.proxy_url = proxy_url
        
        # Initialize TokenTracker
        try:
            from .pricing import TokenTracker
            self.tracker = TokenTracker()
        except ImportError:
            self.tracker = TokenTracker() 

        # Configure settings object for helpers
        self.settings = LLMSettings(
            provider=self.provider,
            model=model,
            api_key=api_key,
            api_endpoint=base_url,
            proxy=proxy_url
        )
        
        self.client = self._initialize_client() if not harnesses.active() else None
        
    def _initialize_client(self):
        if self.provider in ["gemini", "google"]:
            return configure_gemini(self.settings)
        else:
            if self.provider == "avalai" and not self.base_url:
                 self.settings.api_endpoint = "https://api.avalai.ir/v1"
            elif self.provider == "openrouter" and not self.base_url:
                self.settings.api_endpoint = "https://openrouter.ai/api/v1"
            elif self.provider == "custom":
                pass
                
            return configure_openai(self.settings)

    def send_with_retry(
        self, 
        content: str, 
        prompt: str, 
        batch_info: str = "",
        max_retries: Optional[int] = None
    ) -> Tuple[List[Dict[str, Any]], float]:
        
        full_prompt = f"{prompt}\n\nContext:\n{content}"
        
        if harnesses.active():
            def questions(data):
                if isinstance(data, dict):
                    return data.get("questions") or data.get("flashcards")
                return data

            def valid(data):
                items = questions(data)
                return isinstance(items, list) and bool(items) and all(
                    isinstance(q, dict) and isinstance(q.get("question"), str) and q["question"].strip()
                    and (q.get("answer") or q.get("correct_answer")) for q in items
                )

            raw = harnesses.generate(full_prompt, self.tracker, validate=valid)
            return questions(json.loads(raw)), 0.0

        max_retries = max_retries or configured_max_retries()
        for attempt in range(max_retries):
            try:
                if self.provider in ["gemini", "google"]:
                    return self._send_gemini(full_prompt, batch_info)
                else:
                    return self._send_openai(full_prompt, batch_info)
                    
            except Exception as e:
                logger.warning(f"Error (Attempt {attempt+1}/{max_retries}): {e}")
                if attempt < max_retries - 1:
                    time.sleep(2 * (attempt + 1))
                else:
                    logger.error(f"Failed to process chunk {batch_info}")
                    return [], 0.0
                    
        return [], 0.0

    def _send_openai(self, full_prompt: str, batch_info: str):
        if not self.client:
            raise ValueError("OpenAI Client not initialized")

        messages = [
            {"role": "system", "content": "You are a helpful assistant that generates questions in JSON format."},
            {"role": "user", "content": full_prompt}
        ]

        if self.provider == "avalai" and hasattr(self.client.chat.completions, "with_raw_response"):
            raw = self.client.chat.completions.with_raw_response.create(
                model=self.model,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.7
            )
            request_id = raw.headers.get("x-request-id")
            if request_id:
                self.tracker.add_avalai_request(request_id)
            response = raw.parse()
        else:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.7
            )
        
        content = response.choices[0].message.content
        usage = response.usage
        
        if usage:
            track_openai_usage(self.tracker, usage)
        
        try:
            data = json.loads(content)
            if isinstance(data, dict):
                questions = data.get("questions", [])
                if not questions: questions = data.get("flashcards", [])
            elif isinstance(data, list):
                questions = data
            else:
                questions = []
            return questions, 0.0
        except json.JSONDecodeError as error:
            logger.error(f"Failed to parse JSON response for {batch_info}")
            raise AIResponseParseError(f"Failed to parse JSON response for {batch_info}") from error

    def _send_gemini(self, full_prompt: str, batch_info: str):
        if not self.client:
            raise ValueError("Gemini Client not initialized")

        try:
            from google.genai.types import GenerateContentConfig
            response = self.client.models.generate_content(
                model=self.model,
                contents=full_prompt,
                config=GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.7
                )
            )
            text = response.text
             # Gemini usage
            if hasattr(response, "usage_metadata"):
                 self.tracker.add_usage(
                     response.usage_metadata.prompt_token_count,
                     response.usage_metadata.candidates_token_count
                 )
            
            data = json.loads(text)
            if isinstance(data, dict):
                 questions = data.get("questions", data.get("flashcards", []))
            elif isinstance(data, list):
                questions = data
            else:
                questions = []
            return questions, 0.0
        except Exception as e:
             logger.error(f"Failed to parse JSON response (Gemini) for {batch_info}: {e}")
             return [], 0.0
