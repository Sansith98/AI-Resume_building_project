# nlp/work_rewriter.py
from __future__ import annotations
import os, re, json, time
from typing import List, Dict, Tuple, Optional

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

SPLIT_RX = re.compile(r"(?<=[.!?])\s+")

def _sentences_of(t: str) -> List[str]:
    return [p.strip() for p in SPLIT_RX.split(t or "") if p.strip()]

def _truncate_words(t: str, max_words: int) -> str:
    if not t: return t
    w = t.split()
    if len(w) <= max_words: return t
    return " ".join(w[:max_words]).rstrip(",;:.! ") + "."

def _tier_targets(tier: int) -> Tuple[int, int]:
    # Returns (max_sentences, max_words)
    # ✅ UPDATED: Increased bullet depth
    if tier <= 0: return (1, 20)  # Concise (was 12)
    if tier == 1: return (2, 40)  # Standard (was 20)
    return (3, 65)                # Detailed (was 35)

_FORBIDDEN_STARTS = [
    "Assisted", "Responsible for", "Tasked with", "Duties included",
    "Helped", "Worked on", "Participated in", "Supported", "Involved in"
]

_VERBS = {
    "marketing": ["launched","optimized","scaled","orchestrated","refined","analyzed","iterated","drove","boosted","expanded","partnered","collaborated","tested","segmented"],
    "software": ["implemented","designed","refactored","optimized","automated","containerized","deployed","instrumented","integrated","hardened","debugged","profiled"],
    "data": ["analyzed","modeled","visualized","cleaned","validated","experimented","segmented","forecasted","benchmarked","synthesized","queried","joined"],
    "ops": ["streamlined","standardized","documented","retooled","reduced","coordinated","scheduled","prioritized","tracked","resolved","audited"],
    "sales": ["prospected","qualified","negotiated","closed","expanded","upsold","demoed","nurtured","engaged","converted","pitched"],
    "product": ["synthesized","prioritized","scoped","validated","iterated","aligned","launched","measured","partnered","drove","discovered","framed"],
    "generic": ["delivered","improved","coordinated","organized","prepared","created","developed","maintained","enhanced","owned","led","collaborated"]
}

def _guess_domain(title: str, company: str = "", bullets: List[str] = None) -> str:
    t = f"{title} {company} {' '.join(bullets or [])}".lower()
    if any(k in t for k in ["campaign","social","brand","seo","sem","content","marketing","paid media"]): return "marketing"
    if any(k in t for k in ["api","deploy","frontend","backend","microservice","python","react","engineering","software","system"]): return "software"
    if any(k in t for k in ["analysis","sql","tableau","power bi","dataset","experiment","model","statistic","data","a/b"]): return "data"
    if any(k in t for k in ["ops","operation","logistic","vendor","sop","warehouse","inventory"]): return "ops"
    if any(k in t for k in ["sales","crm","pipeline","quota","lead","deal","account"]): return "sales"
    if any(k in t for k in ["product","roadmap","discovery","spec","user story","backlog"]): return "product"
    return "generic"

def _system_prompt() -> str:
    return (
        "You are an expert resume bullet editor. Rewrite each bullet FULLY with new wording while preserving meaning.\n"
        "Rules per tier:\n"
        "- Tier 0: 1 short bullet (~10–12 words). Start with a strong verb; no filler.\n"
        "- Tier 1: 1 bullet (~15–20 words). Add brief context (how/with whom/what tool).\n"
        "- Tier 2: Up to 2 sentences (<=35 words total). Include action + method + impact.\n"
        "General:\n"
        "- Do NOT start with 'Assisted', 'Responsible for', 'Tasked with'. Use stronger verbs.\n"
        "- Do NOT stack verbs (avoid 'Planned drove'; use 'Planned and drove').\n"
        "- Use at most one 'and' per sentence.\n"
        "- Avoid more than two clauses; keep bullets tight.\n"
        "- Professional, global English. No buzzword spam.\n"
        "Targeting (when provided):\n"
        "- If target_role/job_description/why_fit/jd_keywords are provided, tune wording to emphasize the most relevant skills.\n"
        "- DO NOT invent tools, employers, or outcomes. Only rephrase / reframe what exists in the bullets and provided context.\n"
        "- Prefer JD keywords where they naturally fit, but do not keyword-stuff.\n"
        "Output JSON only: {\"bullets\": [ ... ]}.\n"
    )


def _user_prompt(
    bullets: List[str],
    tier: int,
    domain: str,
    verbs: List[str],
    *,
    target_role: str = "",
    job_description: str = "",
    why_fit: str = "",
    jd_keywords: Optional[List[str]] = None,
) -> str:
    max_sents, cap = _tier_targets(tier)
    return json.dumps({
        "tier": tier,
        "guidance": {
            "max_sentences": max_sents,
            "hard_word_cap": cap,
            "forbidden_starts": _FORBIDDEN_STARTS,
            "preferred_verbs": verbs[:10]
        },
        "targeting": {
            "target_role": (target_role or "").strip(),
            "job_description": (job_description or "").strip(),
            "why_fit": (why_fit or "").strip(),
            "jd_keywords": jd_keywords or [],
        },
        "domain": domain,
        "bullets": bullets
    }, ensure_ascii=False)


def _limit_clauses(txt: str) -> str:
    parts = re.split(r"(;|,)", txt)
    if len(parts) > 7:
        txt = "".join(parts[:7])
    return txt

def _validate_line(txt: str, tier: int) -> str:
    max_s, cap = _tier_targets(tier)
    for bad in _FORBIDDEN_STARTS:
        if txt.strip().startswith(bad):
            txt = re.sub(rf"^{re.escape(bad)}\b", "Delivered", txt.strip())
            break
    txt = _limit_clauses(txt)
    sents = _sentences_of(txt)
    if len(sents) > max_s:
        txt = " ".join(sents[:max_s])
    return _truncate_words(txt, cap)

class WorkBulletRewriter:
    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-4o-mini"):
        self.model = model
        self.client = None
        key = api_key or os.getenv("OPENAI_API_KEY")
        if key and OpenAI:
            try:
                self.client = OpenAI(api_key=key)
            except Exception:
                self.client = None

    def rewrite(
        self,
        bullets: List[str],
        tier: int,
        title: str = "",
        company: str = "",
        *,
        target_role: str = "",
        job_description: str = "",
        why_fit: str = "",
        jd_keywords: Optional[List[str]] = None,
        temperature: float = 0.6  # <--- ✅ ADDED THIS
    ) -> List[str]:

        if not bullets:
            return []
        domain = _guess_domain(title, company, bullets)
        verbs = _VERBS.get(domain, _VERBS["generic"])

        # Fallback (no API)
        if not self.client:
            out = []
            for i, b in enumerate(bullets):
                strong = b.strip()
                if any(strong.startswith(x) for x in _FORBIDDEN_STARTS):
                    strong = re.sub(
                        r"^(Assisted|Responsible for|Tasked with|Helped|Worked on|Participated in|Supported|Involved in)\b",
                        verbs[i % len(verbs)].title(),
                        strong
                    )
                out.append(_validate_line(strong, tier))
            cleaned = cleanup_bullets(out)
            cleaned = proofread_bullets(cleaned)
            for i in range(1, len(cleaned)):
                if cleaned[i].split()[:1] == cleaned[i-1].split()[:1]:
                    cleaned[i] = re.sub(r"^\w+", verbs[(i+3) % len(verbs)].title(), cleaned[i], count=1)
            return cleaned

        # API path
        try:
            rsp = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role":"system","content":_system_prompt()},
                          {"role":"user","content":_user_prompt(
                                bullets, tier, domain, verbs,
                                target_role=target_role,
                                job_description=job_description,
                                why_fit=why_fit,
                                jd_keywords=jd_keywords,
                            )}
                            ],
                response_format={"type":"json_object"},
                temperature=temperature, # <--- ✅ UPDATED THIS
                presence_penalty=0.2 if tier==0 else (0.4 if tier==1 else 0.6),
                frequency_penalty=0.4 if tier==0 else (0.6 if tier==1 else 0.8),
                timeout=20,
            )
            raw = rsp.choices[0].message.content or "{}"
            data = json.loads(raw)
            outs: List[str] = []
            for b in (data.get("bullets") or []):
                outs.append(_validate_line(b, tier))
            outs = cleanup_bullets(outs) or [_validate_line(b, tier) for b in bullets]
            outs = proofread_bullets(outs)
            for i in range(1, len(outs)):
                if outs[i].split()[:1] == outs[i-1].split()[:1]:
                    outs[i] = re.sub(r"^\w+", verbs[(i+1) % len(verbs)].title(), outs[i], count=1)
            return outs
        except Exception:
            raw = [_validate_line(b, tier) for b in bullets]
            raw = cleanup_bullets(raw)
            return proofread_bullets(raw)