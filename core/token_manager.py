import os
import sys
import json
from datetime import datetime
from dotenv import load_dotenv

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

STATE_FILE = os.path.join(ROOT_DIR, "agent_state.json")

load_dotenv(os.path.join(ROOT_DIR, ".env"), override=True)

class TokenManager:
    """Manages token budgets across multiple LLM providers (Gemini, Groq, OpenRouter)."""
    
    def __init__(self):
        self.limits = {
            "gemini": int(os.getenv("GEMINI_DAILY_TOKEN_LIMIT", 1400000)),
            "groq": int(os.getenv("GROQ_DAILY_TOKEN_LIMIT", 450000)),
            "openrouter": int(os.getenv("OPENROUTER_DAILY_TOKEN_LIMIT", 500000)) # Adjust based on actual OpenRouter free tier
        }
        self.state = self._load_state()

    def _load_state(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {"tokens": {}}

    def _save_state(self):
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False, indent=2)

    def _get_today_key(self, provider: str) -> str:
        today = datetime.now().strftime("%Y-%m-%d")
        return f"{provider}_{today}"

    def can_spend(self, provider: str, estimated_tokens: int) -> bool:
        """Check if a specific provider has enough budget left for today."""
        limit = self.limits.get(provider, 0)
        today_key = self._get_today_key(provider)
        
        usage = self.state.setdefault("tokens", {}).get(today_key, {"input": 0, "output": 0})
        total_used = usage.get("input", 0) + usage.get("output", 0)
        
        return (total_used + estimated_tokens) <= limit

    def record_spend(self, provider: str, tokens_in: int, tokens_out: int):
        """Record token usage for a provider and save state."""
        today_key = self._get_today_key(provider)
        
        if "tokens" not in self.state:
            self.state["tokens"] = {}
            
        if today_key not in self.state["tokens"]:
            self.state["tokens"][today_key] = {"input": 0, "output": 0, "calls": 0}
            
        self.state["tokens"][today_key]["input"] += tokens_in
        self.state["tokens"][today_key]["output"] += tokens_out
        self.state["tokens"][today_key]["calls"] += 1
        
        self._save_state()

    def get_best_provider(self, estimated_tokens: int = 5000) -> str:
        """Returns the provider with the most remaining budget that can afford the estimated tokens."""
        best_provider = None
        max_remaining = -1
        
        for provider, limit in self.limits.items():
            today_key = self._get_today_key(provider)
            usage = self.state.get("tokens", {}).get(today_key, {"input": 0, "output": 0})
            total_used = usage.get("input", 0) + usage.get("output", 0)
            
            remaining = limit - total_used
            
            if remaining >= estimated_tokens and remaining > max_remaining:
                max_remaining = remaining
                best_provider = provider
                
        return best_provider

    def all_exhausted(self, estimated_tokens: int = 5000) -> bool:
        """Returns True if no providers can afford the estimated tokens."""
        return self.get_best_provider(estimated_tokens) is None

    def get_usage_summary(self) -> dict:
        """Returns a summary of today's usage for the dashboard."""
        summary = {}
        for provider, limit in self.limits.items():
            today_key = self._get_today_key(provider)
            usage = self.state.get("tokens", {}).get(today_key, {"input": 0, "output": 0, "calls": 0})
            total_used = usage.get("input", 0) + usage.get("output", 0)
            
            summary[provider] = {
                "used": total_used,
                "limit": limit,
                "remaining": max(0, limit - total_used),
                "calls": usage.get("calls", 0),
                "pct_used": min(100.0, (total_used / limit * 100) if limit > 0 else 100.0)
            }
        return summary
