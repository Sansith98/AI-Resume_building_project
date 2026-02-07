# nlp/extras_rewriter.py
from __future__ import annotations
import os, re, json
from typing import List, Optional

try:
    from openai import OpenAI
except Exception:
    OpenAI = None

# cleanup + proofreader (safe fallbacks)
try:
    from nlp.text_cleanup import cleanup_bullets
except Exception:
    def cleanup_bullets(lines: List[str]) -> List[str]:
        return [l.strip() for l in (lines or []) if str(l).strip()]

try:
    from nlp.proofreader import proofread_bullets
except Exception:
    def proofread_bullets(lines: List[str]) -> List[str]: return lines

def _tier_targets(tier: int) -> int:
    if tier <= 0: return 10   # words
    if tier == 1: return 18
    return 25

def _truncate_words(txt: str, cap: int) -> str:
    w = txt.split()
    if len(w) <= cap: return txt
    return " ".join(w[:cap]).rstrip(",;:.! ") + "."

def _system_prompt() -> str:
    return (
        "You are an expert editor for extracurriculars/achievements.\n"
        "Rewrite each item fully (not append-only), preserving factual meaning.\n"
        "- Tier 0: short fact only (~8–10 words).\n"
        "- Tier 1: fact + role/context (~12–18 words).\n"
        "- Tier 2: fact + role + recognition/impact (~18–25 words).\n"
        "Use professional, global English; avoid buzzword spam.\n"
        "Output JSON only: {\"items\": [ ... ]}."
    )

def _user_prompt(items: List[str], tier: int) -> str:
    cap = _tier_targets(tier)
    return json.dumps({"tier": tier, "hard_word_cap": cap, "items": items}, ensure_ascii=False)

def _validate_item(txt: str, tier: int) -> str:
    cap = _tier_targets(tier)
    txt = re.sub(r"\s{2,}", " ", txt or "").strip()
    txt = _truncate_words(txt, cap)
    if not re.search(r"[.!?]$", txt):
        txt += "."
    return txt

class ExtrasRewriter:
    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-4o-mini"):
        self.client = None
        key = api_key or os.getenv("OPENAI_API_KEY")
        if key and OpenAI:
            try:
                self.client = OpenAI(api_key=key)
            except Exception:
                self.client = None
        self.model = model

    def rewrite(self, items: List[str], tier: int) -> List[str]:
        if not items:
            return []
        if not self.client:
            raw = [_validate_item(i, tier) for i in items]
            raw = cleanup_bullets(raw)
            return proofread_bullets(raw)

        try:
            rsp = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role":"system","content":_system_prompt()},
                          {"role":"user","content":_user_prompt(items, tier)}],
                response_format={"type":"json_object"},
                temperature=0.3 if tier==0 else (0.6 if tier==1 else 0.9),
                timeout=15
            )
            raw = rsp.choices[0].message.content or "{}"
            data = json.loads(raw)
            out = [_validate_item(i, tier) for i in (data.get("items") or [])]
            out = cleanup_bullets(out) or [_validate_item(i, tier) for i in items]
            return proofread_bullets(out)
        except Exception:
            raw = [_validate_item(i, tier) for i in items]
            raw = cleanup_bullets(raw)
            return proofread_bullets(raw)
