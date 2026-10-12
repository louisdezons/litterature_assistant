# Scholar Inbox reading assistant

Project: `/path/to/litterature_assistant`

Research focus: **multimodal navigation models for unstructured navigation**.

The assistant retrieves the first five papers in your existing personalized Scholar Inbox
digest and reads the full PDFs through the configured reading agent (Codex CLI or OpenCode
CLI; see the backend section of the README). It writes daily summaries
in `YYYY-MM-DD/Summary.md`, alongside detailed `<Paper title>.md` notes in the same dated folder. It leaves your own writing outside generated
sections intact. Source PDFs and images stay in the project folder.

## Authentication and daily reading

Authentication has been verified using a Scholar Inbox email login link. Daily runs reuse
that saved session. If it expires:

1. Open Terminal and run `~/litterature_assistant/run.sh login --magic-link`.
2. Open a recent Scholar Inbox email in Proton Mail. Right-click the link to your
   personalized digest/login and choose **Copy Link**. Use the original email link
   containing `sha_key`, not a paper URL or the browser's address after logging in.
3. Paste the link at the hidden Terminal prompt and press Enter. Nothing is displayed
   while pasting; wait for **Scholar Inbox login verified**.
4. Run `~/litterature_assistant/run.sh run` to continue reading.

Keep the link private. The project README contains the complete authentication instructions.
Password login can be blocked by Scholar Inbox's browser security verification.

Daily execution is scheduled for 08:00 Paris time through Codex. `Summary.md` gives very
short descriptions whose length follows relevance. Individual paper notes range from
brief to deep according to thesis interest and evidence quality. Missing full text remains
pending. Use `~/litterature_assistant/run.sh status` to inspect the latest finished run.

Figures and equations link to local source crops. Transcribed equations and AI-generated
scientific interpretations require checking against the source. Missing full texts remain
marked pending rather than being represented as fully read papers.

