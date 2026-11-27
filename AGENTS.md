# Project location

The canonical repository is the root of this checkout. Run development commands
and Docker Compose here. Keep local configuration, credentials, reading state and
paper assets here, and preserve the notes connection in private `config.toml`.
If `AGENTS.local.md` exists, read it for machine-specific paths and instructions;
it is private and must not be committed.

# Summary formatting

When writing paper summaries and analyses, enclose mathematical expressions in `$...$`` or
`$$ ... $$` delimiters. Prefer the single `$` to avoid skipping to mich lines in the resultimf .md file.
(Even if it is written as an equation in the pdf, adapt to the length of the expression.)
Do not use `\( ... \)` or `\[ ... \]` math delimiters.
Keep the LaTeX syntax inside the delimiters intact.

# Temporary development images

Delete temporary JPG/JPEG screenshots and other images created for development or
visual verification after use. Do not retain them in the repository or copy them
into backups. This does not apply to paper figures, source assets, or user data.

# Workflow
Every time we open a new chat and implement a functionality or a fix, commit and push the
modifications accordingly at the end of the chat. Whenever you think the task is done you can ask wether
it is time to commit or not. But do not do so before being told.