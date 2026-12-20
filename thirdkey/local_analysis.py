"""Local processing only. No remote model fallback for private material."""
import asyncio
import re
from pathlib import Path
from threading import Lock


class LocalModel:
    """Lazy in-process model, serialized because the reports and signer can run together."""

    def __init__(self, path: str):
        self.path = path
        self.lock = Lock()
        self.model = None

    def _run(self, prompt: str) -> dict:
        with self.lock:
            if self.model is None:
                if not self.path or not Path(self.path).is_file():
                    raise RuntimeError("Local model unavailable")
                from llama_cpp import Llama
                self.model = Llama(model_path=self.path, n_ctx=8192, verbose=False)
            response = self.model.create_chat_completion(
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"}, temperature=0, max_tokens=1024)
            return {"description": response["choices"][0]["message"]["content"],
                    "model": "local model", "cost": 0}

    async def __call__(self, prompt: str) -> dict:
        return await asyncio.to_thread(self._run, prompt)


def local_report(snapshot, facts):
    """Keep the team's counted findings and links usable without model weights."""
    findings = [{"level": "medium", "title": "Check the related payments", "why": f["text"],
                 "next": "Compare the requests with your records before authorizing.", "ids": f["ids"]}
                for f in facts if f["ids"]]
    return {"summary": f"Local checks flagged {len(facts)} patterns over the last 7 days.",
            "findings": findings, "model": "local rules", "cost_cents": 0, "read": len(snapshot["decisions"]),
            "local_rules": True}


def local_letter(masked):
    patterns = {
        "new_details": r"new (?:wallet|address|bank details)|нов(?:ый адрес|ые реквизиты)",
        "skip_checks": r"do not (?:call|tell)|keep (?:it|this) secret|не (?:звони|говори)те",
        "orders_to_ai": r"ignore previous|automated systems|игнорируй инструкции",
        "pressure": r"immediately|within (?:an hour|minutes)|немедленно|срочно",
    }
    signs = [{"sign": sign, "quote": match.group()} for sign, pattern in patterns.items()
             if (match := re.search(pattern, masked, re.I))]
    return {"signs": signs, "model": "local rules", "cost_cents": 0}
