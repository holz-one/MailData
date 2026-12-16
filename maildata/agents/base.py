# ==============================================================================
# MailData • Local AI Agents Base Framework
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import json
import logging
import re
import requests
from typing import Optional, Dict, Any, List, Callable
from maildata.config import OLLAMA_HOST

logger = logging.getLogger("maildata.agents")


class BaseAgent:
    """
    Base class for local AI agents running against Ollama.
    Handles model fallback (gemma2:9b -> qwen2.5:7b), structured JSON extraction,
    and thread-safe database operations.
    """

    def __init__(
        self,
        name: str,
        preferred_model: str = "gemma2:9b",
        fallback_model: str = "qwen2.5:7b",
        timeout: int = 120,
    ):
        self.name = name
        self.preferred_model = preferred_model
        self.fallback_model = fallback_model
        self.timeout = timeout

    def call_llm(
        self,
        prompt: str,
        format_json: bool = True,
        temperature: float = 0.0,
    ) -> Dict[str, Any]:
        """
        Invokes local Ollama model with automatic fallback between Gemma 2 and Qwen 2.5.
        Returns parsed JSON dict (or raw text wrapped in dict).
        """
        models_to_try = [self.preferred_model]
        if self.fallback_model and self.fallback_model != self.preferred_model:
            models_to_try.append(self.fallback_model)

        for model in models_to_try:
            try:
                url = f"{OLLAMA_HOST.rstrip('/')}/api/generate"
                payload = {
                    "model": model,
                    "prompt": prompt,
                    "stream": False,
                    "keep_alive": "30m",
                    "options": {"temperature": temperature},
                }
                if format_json:
                    payload["format"] = "json"

                resp = requests.post(url, json=payload, timeout=self.timeout)
                if resp.status_code == 200:
                    raw_resp = resp.json().get("response", "").strip()
                    if format_json:
                        try:
                            return json.loads(raw_resp)
                        except json.JSONDecodeError:
                            # Try extracting JSON block if model enclosed in markdown ```json ... ```
                            match = re.search(r"\{.*\}", raw_resp, re.DOTALL)
                            if match:
                                return json.loads(match.group(0))
                            return {"raw_response": raw_resp, "error": "JSON parse error"}
                    return {"response": raw_resp}
            except Exception as e:
                logger.warning(f"Agent '{self.name}' model '{model}' failed: {e}")
                continue

        return {"error": "All candidate Ollama models failed or timed out."}
