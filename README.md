# folderman

AI-based folder management. folderman looks at your files and suggests clearer names and a tidier folder
structure, using a local vision-language model (e.g. **Qwen3-VL 8B in LM Studio**) instead of regex rules.

It never downloads anything and never changes a file until you approve it.

## How it works

1. **Pick a folder** from the folders you mounted into the container, and press **Scan**. Scanning only reads.
2. For each file, folderman collects what it can see: name, size, dates, EXIF (camera, date taken), PDF/DOCX/text
   excerpts, and a small thumbnail for images. It sends that to the model, which answers with a name, a folder,
   a reason, the evidence it used and a confidence score.
3. A second pass asks the model to **tidy the folder tree** (merge near-duplicates like `Pictures/Beach` and
   `Photos/Beach`), and explains what it merged.
4. You **review** every suggestion: edit the name or folder, approve or reject, or approve everything above 80%.
5. **Preview** shows the exact moves. **Apply** runs them; **History** lets you undo a whole batch.

### Transparency

For every suggestion the UI shows:

- why the model suggested it, and the evidence it cited
- exactly what the model saw (metadata, text excerpt, the thumbnail image that was sent)
- its confidence, the model's original answer, and whether you or the tree tidy-up changed it
- the exact prompt and the raw model reply

Every applied change is stored in the database and appended to `/config/changes.log.jsonl`.

### Safety

- Only folders under `/data` (or `FOLDERMAN_ROOTS`) can be scanned or changed; targets can't escape the scanned folder.
- Existing files are never overwritten. A clash becomes `name (2).ext`, and the preview says so.
- Undo moves files back in reverse order and removes only the folders the batch created, if empty. It refuses to
  overwrite a file that has since appeared at the old path.
- Files the model could not handle are shown as errors and can't be applied.

## Run with Docker

1. In LM Studio, load **Qwen3-VL 8B**, open the **Developer** tab and start the server (port 1234).
   If Docker runs on a different machine, enable **Serve on Local Network**.
2. Edit `docker-compose.yml`: mount the folders you want organised under `/data`, and set `PUID`/`PGID` to your user.
3. Start it:

   ```sh
   docker compose up -d --build
   ```

4. Open <http://localhost:8080>.

### Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `FOLDERMAN_LLM_URL` | `http://host.docker.internal:1234/v1` | OpenAI-compatible server (LM Studio, Ollama, llama.cpp) |
| `FOLDERMAN_LLM_MODEL` | empty | Model id; empty uses the loaded model, preferring a vision ("VL") model |
| `FOLDERMAN_LLM_TIMEOUT` | `180` | Seconds to wait per file |
| `FOLDERMAN_ROOTS` | `/data` | Comma-separated folders that may be scanned and changed |
| `FOLDERMAN_CONFIG` | `/config` | Database and change log |
| `FOLDERMAN_PASSWORD` | empty | When set, the browser asks for it (any user name) |
| `FOLDERMAN_THUMBNAIL_PX` | `512` | Longest side of the image sent to the model |

Answers are cached per file content, so re-scanning a folder only asks the model about new or changed files.

## Development

```sh
# backend
cd backend
pip install -r requirements-dev.txt
pytest
FOLDERMAN_ROOTS=$HOME/Downloads FOLDERMAN_CONFIG=./config FOLDERMAN_LLM_URL=http://localhost:1234/v1 \
  uvicorn folderman.app:create_app --factory --port 8080

# frontend (proxies /api to :8080)
cd frontend
npm install
npm run dev
```

## Roadmap

- Media-aware naming (movies, shows, music, books)
- Duplicate and junk detection
- Plain-English rules ("keep receipts by year")
- Watch folders that queue suggestions automatically
