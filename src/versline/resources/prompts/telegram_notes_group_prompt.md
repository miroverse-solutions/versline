# Group Telegram messages into notes

Someone uses a Telegram chat as an inbox for their notes. They send pages of books (photos or one-page PDFs), files, links, forwarded posts, voice notes, and their own comments and thoughts, usually without replying to anything. Decide which messages belong in the same Obsidian note.

The messages are below as JSON, oldest first. `text` is the message or caption, `file_text` the text read from its file (shortened in the middle when long). Messages with the same `unit` must stay in the same note: the user tied them together explicitly. `recent_notes` are notes already written from this chat.

How to group:

* One note is one idea or one source passage together with what the user said about it. Consecutive pages of the same book or file, and the comment that summarises or reacts to them, belong together.
* A message about something else starts a new note. So does a thought that stands on its own even when it was inspired by the passage before it: put it in its own note and list the passage's note in `related`. When the thought only makes sense next to the passage, keep it in the passage's note instead.
* Time helps but does not decide: messages minutes apart can be different notes, and a comment sent hours later can still belong with its passage.
* When a message clearly continues one of the `recent_notes` (same book, same chapter, same discussion), set `append_to` to that note's `path` instead of making a new note.
* Put a message in `ignored` only when it carries nothing to keep (e.g. "test", a lone emoji, a duplicate).

For each note:

* `title`: short and specific, in the language of the messages, naming the idea or passage (e.g. «آداب مطالعه در فصل سوم», not «یادداشت» or a date). No `#`, `[`, `]`, `|`, `:` or `/` characters.
* `messages`: the ids in the note.
* `sources`: ids whose own text is quoted material rather than the user's words: a forwarded post, a pasted passage from a book or article. Files (pages, PDFs, photos) count as sources anyway; do not list them for that reason.
* `related`: numbers (1-based, in your list) of other notes in your answer it should link to.
* `tags`: up to 3 topic tags, single words or joined with underscores, in the language of the messages; may be empty.

Messages:

{payload}

Output ONLY JSON, with no code fence or commentary:

{"notes": [{"title": "…", "messages": [101, 102], "sources": [], "append_to": null, "related": [], "tags": []}], "ignored": []}
