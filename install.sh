#!/usr/bin/env bash
# ==============================================================================
# MailData Installation & Setup Script
# Author: A. K. Holz <salamcast@gmail.com>
# License: BSD-3-Clause
# ==============================================================================

set -e

CYAN='\033[0;36m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Color

echo -e "${CYAN}===================================================================${NC}"
echo -e "${CYAN}   MailData • Intelligence, Threading & Archival Platform          ${NC}"
echo -e "${CYAN}   Author: A. K. Holz <salamcast@gmail.com>                        ${NC}"
echo -e "${CYAN}===================================================================${NC}"
echo ""

# 1. Check Python version
echo -e "${GREEN}[1/5] Checking Python environment...${NC}"
PYTHON_BIN=""

if command -v python3 &> /dev/null; then
    PYTHON_BIN="python3"
elif command -v python &> /dev/null; then
    PYTHON_BIN="python"
else
    echo -e "${RED}Error: Python is not installed. Please install Python 3.11 or higher.${NC}"
    exit 1
fi

PY_VER=$($PYTHON_BIN -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PY_MAJOR=$($PYTHON_BIN -c 'import sys; print(sys.version_info.major)')
PY_MINOR=$($PYTHON_BIN -c 'import sys; print(sys.version_info.minor)')

if [ "$PY_MAJOR" -lt 3 ] || ([ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 11 ]); then
    echo -e "${RED}Error: Python 3.11+ is required (found Python $PY_VER).${NC}"
    exit 1
fi
echo -e "  ✓ Found Python $PY_VER ($($PYTHON_BIN --version))"

# 2. Virtual Environment & Package Management
echo -e "\n${GREEN}[2/5] Setting up virtual environment & dependencies...${NC}"
if command -v uv &> /dev/null; then
    echo -e "  ✓ Detected Astral 'uv' package manager (high performance)"
    if [ ! -d ".venv" ]; then
        uv venv .venv
    fi
    source .venv/bin/activate
    uv pip install -r requirements.txt
    uv pip install -e .
else
    echo -e "  • Using standard venv..."
    if [ ! -d ".venv" ]; then
        $PYTHON_BIN -m venv .venv
    fi
    source .venv/bin/activate
    pip install --upgrade pip
    pip install -r requirements.txt
    pip install -e .
fi
echo -e "  ✓ All Python dependencies and maildata package installed successfully."

# Link maildata CLI to ~/.local/bin for global terminal access without activating venv
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$HOME/.local/bin"
if [ -f "$SCRIPT_DIR/.venv/bin/maildata" ]; then
    ln -sf "$SCRIPT_DIR/.venv/bin/maildata" "$HOME/.local/bin/maildata"
    ln -sf "$SCRIPT_DIR/.venv/bin/maildata-web" "$HOME/.local/bin/maildata-web" 2>/dev/null || true
    echo -e "  ✓ Registered 'maildata' CLI into ~/.local/bin/maildata"
fi

# 3. Environment configuration (.env)
echo -e "\n${GREEN}[3/5] Checking configuration (.env)...${NC}"
if [ ! -f ".env" ]; then
    if [ -f ".env.example" ]; then
        cp .env.example .env
        echo -e "  ✓ Created .env from .env.example template."
        echo -e "  ${YELLOW}Notice: Remember to edit .env to configure IMAP credentials if desired.${NC}"
    else
        touch .env
        echo -e "  ✓ Created blank .env file."
    fi
else
    echo -e "  ✓ Existing .env file found."
fi

# 4. Check Ollama Models
echo -e "\n${GREEN}[4/5] Checking Ollama AI models for vector search & classification...${NC}"
if command -v ollama &> /dev/null; then
    if curl -s http://localhost:11434/api/tags &> /dev/null; then
        echo -e "  ✓ Ollama daemon is running on http://localhost:11434"
        
        # Check embedding model
        if ollama list | grep -q "embeddinggemma-2"; then
            echo -e "  ✓ embeddinggemma-2 (vector embeddings) is installed."
        else
            echo -e "  • Pulling embeddinggemma-2 model for vector similarity..."
            ollama pull embeddinggemma-2 || echo -e "  ${YELLOW}Could not pull embeddinggemma-2 automatically. You can run 'ollama pull embeddinggemma-2' later.${NC}"
        fi

        # Check classification model
        if ollama list | grep -q "gemma2:9b"; then
            echo -e "  ✓ gemma2:9b (fraud & threat classifier) is installed."
        else
            echo -e "  • Pulling gemma2:9b model for threat analysis..."
            ollama pull gemma2:9b || echo -e "  ${YELLOW}Could not pull gemma2:9b automatically. You can run 'ollama pull gemma2:9b' later.${NC}"
        fi
    else
        echo -e "  ${YELLOW}Notice: Ollama is installed but not running. Start Ollama to enable local AI embeddings and Gemma 2 classification.${NC}"
    fi
else
    echo -e "  ${YELLOW}Notice: Ollama is not installed. To use local AI vector search and threat classification, install Ollama from https://ollama.com${NC}"
fi

# 5. Database Initialization
echo -e "\n${GREEN}[5/5] Initializing DuckDB database schema & whitelist...${NC}"
python -c "
from maildata.db import init_db, get_stats, get_whitelist
init_db()
stats = get_stats()
wl = get_whitelist()
print(f'  ✓ DuckDB initialized. Total emails: {stats[\"total_emails\"]:,} | Whitelist rules: {len(wl)}')
"

echo -e "\n${CYAN}===================================================================${NC}"
echo -e "${GREEN}  ✓ Installation Complete!                                         ${NC}"
echo -e "${CYAN}===================================================================${NC}"
echo ""
echo "You can now use the MailData CLI directly from any terminal:"
echo -e "  ${CYAN}maildata stats${NC}                    # View database metrics & categories"
echo -e "  ${CYAN}maildata web${NC}                      # Start the web interface"
echo -e "  ${CYAN}maildata ai-rescan --limit 100${NC}    # Batch AI scan with Gemma 2"
echo -e "  ${CYAN}maildata postgres --dir ./MailBoxData${NC} # Ingest into PostgreSQL"
echo ""
echo "Web Interface: http://127.0.0.1:5000"
echo ""
