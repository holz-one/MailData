# Installation

## Option A: Automated Setup (Recommended)

```bash
chmod +x install.sh
./install.sh
```

The script automatically:
1. Validates Python >= 3.11.
2. Configures a virtual environment using `uv` (if installed) or standard `venv`.
3. Installs all required packages from `requirements.txt`.
4. Creates your `.env` configuration file from `.env.example`.
5. Connects to Ollama and ensures `embeddinggemma-2` and `gemma2:9b` models are ready.
6. Initializes `databases/emails.duckdb` schema and seeds default whitelist rules.

## Option B: Manual Installation

### Set Up Virtual Environment

Using **uv** (recommended):
```bash
uv venv .venv
source .venv/bin/activate
uv pip install -r requirements.txt
```

Using standard **pip**:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Configure Environment (`.env`)

```bash
cp .env.example .env
```

Edit `.env` to configure your settings:
```ini
# Database Path
DUCKDB_PATH=databases/emails.duckdb
MAILDATA_DATABASE=duckdb             # or ducklake

# Local Ollama AI Settings
OLLAMA_HOST=http://localhost:11434
LOCAL_EMBEDDING_MODEL=embeddinggemma-2
LOCAL_CLASSIFIER_MODEL=gemma2:9b

# Optional: Gemini API key. Only used with EMBEDDING_PROVIDER=gemini, as it sends the text of your mail to Google
GEMINI_API_KEY=your_gemini_api_key

# Web Server
FLASK_HOST=127.0.0.1
FLASK_PORT=5000
FLASK_DEBUG=True

# IMAP Account Credentials
ICLOUD_USER=your_username@icloud.com
ICLOUD_PASS=xxxx-xxxx-xxxx-xxxx

GMAIL_USER=your_username@gmail.com
GMAIL_PASS=xxxx-xxxx-xxxx-xxxx

HOTMAIL_USER=your_username@hotmail.com
HOTMAIL_PASS=your_password
```

### Pull Local Ollama Models

Ensure Ollama is running (`ollama serve`), then pull the models:
```bash
# 768-dimensional Vector Embeddings Model (740M)
ollama pull embeddinggemma-2

# Threat Hunting & Intelligence Classifier (9B)
ollama pull gemma2:9b

# Optional Fallback Model (7B)
ollama pull qwen2.5:7b
```
