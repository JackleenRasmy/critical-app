# AI Critical Appraisal Assistant

A Django application that appraises a medical publication against the matching
CASP checklist. A reviewer uploads a PDF; the application identifies the study
design, answers every checklist question with quoted evidence and page numbers,
scores each section of the paper, and produces a report that can be reviewed,
edited, approved and exported to PDF or DOCX.

Every result is an AI-generated draft until a human reviews it. The section and
overall scores are defined by this application. They are not an official CASP
score and not a validated quality scale.

## Setup

Requires Python 3.11 or later. Commands are for Windows PowerShell, run from the
project folder.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

Copy-Item .env.example .env        # then edit .env (see "AI model")

python manage.py migrate
python manage.py load_casp --from-json   # loads the 11 validated checklists
python manage.py createsuperuser         # your first sign-in account (administrator)
python manage.py runserver
```

Open http://127.0.0.1:8000/ and sign in.

The `db.sqlite3` delivered with the project already has the migrations applied
and the 11 checklists loaded, so `migrate` and `load_casp` are only needed for a
fresh database.

### Accounts and sign-in

Every page requires sign-in; an unauthenticated request is sent to `/login/`.
There is no self-registration.

- `python manage.py createsuperuser` creates the first administrator.
- An administrator adds other people at http://127.0.0.1:8000/admin/ under
  **Users** (the **Admin** link in the header). Tick **Staff status** only for
  people who should manage checklists and scoring weights.
- Passwords are changed or reset by an administrator on the same page, or with
  `python manage.py changepassword <username>`.
- The name shown as reviewer in the audit trail is the account's first and last
  name, or the username if they are empty.

A sign-in lasts 12 hours (`SESSION_HOURS`) and ends when the browser is closed.

### AI model

The appraisal is done by a language model. `LLM_PROVIDER` in `.env` chooses it.

**Ollama (default)** runs the model on your own machine, so the publication
never leaves it.

1. Install Ollama from https://ollama.com and make sure it is running.
2. Pull a model, for example `ollama pull llama3.2`.
3. Set `OLLAMA_MODEL` in `.env` to that model's name and restart the server.

Things that matter with a local model:

- **Context window.** The whole paper is sent with every request.
  `OLLAMA_NUM_CTX` (default 16384 tokens) must be large enough for it; roughly
  1,000 tokens per page plus 3,000. A paper that does not fit is refused with a
  message that states the value needed. It is never silently cut short.
- **Model quality.** Small models (under about 8 billion parameters) often
  misclassify the design, give shallow reasoning and misquote the paper.
  Misquotes are caught: quotes that are not found in the publication are
  labelled as such and do not count towards any score. Use the largest model
  your hardware can run.
- **Speed.** Without a GPU an appraisal can take from tens of minutes to hours.
- Tables and figures are read only through the extracted text; a local model
  is not sent the PDF itself.

**OpenAI API** (`LLM_PROVIDER=openai`) sends the publication to OpenAI. An
appraisal takes minutes instead of hours, and a large model gives a far better
appraisal than a small local one.

1. Create an API key at https://platform.openai.com/api-keys. API use is billed
   separately from a ChatGPT subscription; set a monthly spending limit there.
2. In `.env`: `LLM_PROVIDER=openai`, `OPENAI_API_KEY=...`, and optionally
   `OPENAI_MODEL` (default `gpt-5.5`; any model your account can use that
   supports structured outputs).
3. Restart the server.

The PDF itself is sent with the text so the model can read tables and
figures; set `APPRAISAL_ATTACH_PDF=false` to send only the text (cheaper).
OpenAI is asked not to store the requests (`store=false`).

**Claude API** (optional, `LLM_PROVIDER=claude`) sends the publication to
Anthropic and needs `pip install anthropic` plus either `ant auth login` or
`ANTHROPIC_API_KEY` in `.env`.

Restart the server after changing any of these. If the model is not available,
a banner at the top of every page says why, and an appraisal stops with a clear
message instead of producing results.

## Using it

1. **Workspace** — upload a publication PDF. The design can be left on
   "detect automatically" or chosen by hand.
2. If the design is detected with confidence below the threshold (0.75 by
   default), the appraisal pauses and asks you to confirm the design before any
   checklist is applied.
3. **Appraisal tabs** — Overview, Study Summary, CASP Checklist, Quality Scores,
   Report. Every answer and score lists its evidence; clicking a quote opens the
   source page with the quote highlighted.
4. **Review** — edit or confirm any CASP answer or section score, ask for a
   deeper analysis of one item, or regenerate a part. Each item is labelled
   AI-generated, human-confirmed or human-edited.
5. **Approve** — locks the appraisal. It can be reopened.
6. **Export** — PDF or DOCX, with the same content as the Report tab.

## CASP checklists

The 11 checklist PDFs in `data/casp_pdfs/` are the only source. Nothing is
downloaded and no question is written by hand or by the AI.

- `python manage.py load_casp` extracts each PDF to `data/casp_json/`, validates
  it and imports it.
- Validation re-reads the PDF with a second, independent extractor and checks
  that every question and guidance line appears verbatim, that the text of the
  PDF is covered in order, and that the question counts are consistent. A
  checklist that fails validation is not imported.
- The agent reads the active checklist from the database. It never re-reads the
  PDFs or searches the web.

**Checklist Library** (in the application, staff login required for changes):
upload a new checklist PDF, see its validation report, and activate or
deactivate a version. One version per study design is active at a time. Earlier
appraisals keep the version they were made with.

Version labels are taken from the PDF file names.

The CASP checklists are published under a Creative Commons
Attribution-NonCommercial-ShareAlike licence. Check that your intended use is
compatible with it.

## Scoring

- The AI rates predefined, design-specific criteria for each of 11 sections as
  met, partially met, not met, not reported or not applicable, with evidence.
- The application, not the AI, computes the scores: met = 1, partially met =
  0.5, not met and not reported = 0. Not-applicable criteria are left out.
  Ratings whose evidence could not be found in the publication are left out too.
- Each section also gets separate methodology and reporting sub-scores, so weak
  methods can be told apart from weak reporting.
- The overall score is the weighted mean of the included sections. Sections that
  do not apply are excluded and the remaining weights are rescaled to 100%.

**Scoring Method** (in the application) shows every criterion and weight. Staff
can change the weights per study design or reset them to the defaults.

## Evidence checks

Every quote the AI returns is searched for in the extracted text of the
publication and labelled: verified on the cited page, verified on a different
page, approximate match, or not found. Quotes that are not found are shown as
such and never count towards a score.

## Configuration

All settings are environment variables read from `.env`; see `.env.example`.
The main ones:

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | `ollama`, `openai` or `claude` |
| `OPENAI_API_KEY` | — | OpenAI key (OpenAI provider only) |
| `OPENAI_MODEL` | `gpt-5.5` | OpenAI model |
| `OPENAI_TIMEOUT` | `900` | Seconds to wait for one OpenAI request |
| `OLLAMA_MODEL` | `llama3.2` | Ollama model name |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama server address |
| `OLLAMA_NUM_CTX` | `16384` | Context window in tokens |
| `OLLAMA_NUM_PREDICT` | `6000` | Longest answer per request, in tokens |
| `OLLAMA_TIMEOUT` | `3600` | Seconds to wait for one request |
| `APPRAISAL_MODEL` | `claude-opus-5-5` | Claude model (Claude provider only) |
| `APPRAISAL_EFFORT` | `high` | Reasoning effort for the standard run (OpenAI and Claude) |
| `APPRAISAL_DEEP_EFFORT` | `xhigh` | Effort for "deeper analysis" (OpenAI and Claude) |
| `APPRAISAL_ATTACH_PDF` | `true` | OpenAI and Claude: send the PDF itself as well as the text |
| `APPRAISAL_REFUSAL_FALLBACK` | `default` | Claude only: re-run a declined request on a fallback model; `off` disables |
| `DESIGN_CONFIDENCE_THRESHOLD` | `0.75` | Below this the user confirms the design |
| `MAX_UPLOAD_MB` | `30` | Upload size limit |

Before any use beyond a single machine, set `DJANGO_SECRET_KEY`,
`DJANGO_DEBUG=false` and `DJANGO_ALLOWED_HOSTS`, serve the application over
HTTPS and set `COOKIE_SECURE=true`. Any signed-in user can see every appraisal;
there is no per-user separation. The sign-in page has no lockout after repeated
wrong passwords.

## Project layout

```
config/                     Django settings and URLs
appraisal/
  models.py                 Checklists, publications, appraisals, answers, scores, audit log
  views.py, urls.py         Pages and actions
  services/
    casp_extractor.py       CASP PDF -> structured checklist, and its validation
    casp_store.py           JSON files and database import
    pdf_ingest.py           Publication text, tables, captions, metadata, sections
    prompts.py              Prompts and answer schemas
    llm_ollama.py, llm_openai.py, llm.py   Model calls: Ollama, OpenAI, Claude
    agent.py                The appraisal pipeline (background, resumable)
    evidence.py             Quote verification
    scoring.py              Criteria, weights and score calculation
    report.py, report_blocks.py, charts.py, exporters.py   Report, PDF, DOCX
  management/commands/load_casp.py
  templates/, static/       Interface
  tests/                    Test suite
data/casp_pdfs/             Source CASP checklists
data/casp_json/             Extracted, validated checklists
```

## Tests

```powershell
python manage.py test appraisal
```

The tests replace the model with a stub, so they need no model, no credentials
and make no network calls. They cover checklist extraction and validation,
ingestion, the pipeline, evidence verification, scoring, review, approval and
both exports.

## Known limits

- Scanned PDFs without a text layer are rejected; there is no OCR.
- Tables are extracted where the PDF exposes them; figures are read only
  through their captions (the OpenAI and Claude providers also read the attached PDF).
- Appraisals run in background threads of the web process. This suits a single
  server; an interrupted run can be resumed with **Retry**.
