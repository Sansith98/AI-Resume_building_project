# nlp/profile_rewriter.py
# ======================================================================
# Expanded, production-ready profile rewriter
#
# Goals:
#  - Rewrite the PROFILE section with *fresh wording* (no templatey openers)
#  - Scale content richness by tier (0=minimal, 1=balanced, 2=rich)
#  - Respect hard sentence + word caps (per tier)
#  - Flavor with JD keywords without inventing facts
#  - Guard against samey/ban-listed openers (e.g., "Enthusiastic", "As a ...")
#  - Apply global cleanup + grammar proofread (optional but recommended)
#  - Deterministic fallback when API unavailable
# ======================================================================

from __future__ import annotations
import os
import re
import json
import time
import hashlib
from typing import Dict, Any, List, Tuple, Optional

# --------------------------- Optional deps -----------------------------

try:
    # pip install openai>=1.0
    from openai import OpenAI
except Exception:
    OpenAI = None  # graceful fallback path used if missing

# Optional global cleanup (punctuation/clauses/verb fixes)
try:
    from nlp.text_cleanup import cleanup_paragraph
except Exception:
    def cleanup_paragraph(p: str) -> str:
        # Fallback: minimal whitespace normalization; do not fail hard.
        return re.sub(r"\s{2,}", " ", (p or "")).strip()

# Optional proofreader (grammar polish; uses language-tool if available)
try:
    from nlp.proofreader import proofread_paragraph
except Exception:
    def proofread_paragraph(p: str) -> str:
        # Fallback: no-op if proofreader module not present
        return p

# ----------------------------- Utilities ------------------------------

SPLIT_RX = re.compile(r"(?<=[.!?])\s+")

def _sentences_of(text: str) -> List[str]:
    """
    Split a paragraph into sentences using a light-weight regex boundary.
    Keeps period/exclamation/question marks as enders.
    Empty/whitespace-only segments are removed.
    """
    if not text:
        return []
    return [p.strip() for p in SPLIT_RX.split(text) if p and p.strip()]

def _truncate_words(text: str, max_words: int) -> str:
    """
    Hard-truncate a string to `max_words` while maintaining a clean ending.
    Adds a terminal period if punctuation is missing.
    """
    if not text:
        return text
    words = text.split()
    if len(words) <= max_words:
        # ensure ending punctuation
        if not re.search(r"[.!?]$", text.strip()):
            return text.rstrip(",;: ") + "."
        return text
    clipped = " ".join(words[:max_words]).rstrip(",;:.! ")
    if not re.search(r"[.!?]$", clipped):
        clipped += "."
    return clipped

def _normalize_spaces(text: str) -> str:
    """Collapse multiple spaces and strip."""
    return re.sub(r"\s{2,}", " ", (text or "")).strip()

def _safe_join_sentences(sents: List[str], max_sentences: int) -> str:
    """
    Join up to `max_sentences` sentences into a paragraph.
    Ensures each sentence ends cleanly and that the final text does as well.
    """
    sents = [s.strip() for s in sents if s and s.strip()]
    if len(sents) > max_sentences:
        sents = sents[:max_sentences]
    joined = " ".join(
        s if re.search(r"[.!?]$", s) else (s.rstrip(",;: ") + ".")
        for s in sents
    )
    if not re.search(r"[.!?]$", joined):
        joined = joined.rstrip(",;: ") + "."
    return joined

# ---------------------------- JD keywords -----------------------------

def _jd_keywords(text: str, k: int = 10) -> List[str]:
    """
    Very lightweight heuristic keyword extractor from a JD string.
    - favors multi-word phrases slightly
    - removes trivial stop words
    """
    if not text:
        return []
    stop = {
        "and","or","for","with","the","a","an","to","of","in","on","at","by",
        "from","as","is","are","this","that","it","we","you","our","their"
    }
    words = re.findall(r"[A-Za-z][A-Za-z+/.-]{1,}", text.lower())
    freq: Dict[str, int] = {}
    for w in words:
        if w in stop or len(w) < 3:
            continue
        freq[w] = freq.get(w, 0) + 1
    phrases = re.findall(r"\b([A-Za-z]{3,}\s+[A-Za-z]{3,})\b", text.lower())
    for p in phrases:
        if any(t in stop for t in p.split()):
            continue
        freq[p] = freq.get(p, 0) + 2
    # Top-k by frequency desc, tie-break lexicographically
    return [w for w, _ in sorted(freq.items(), key=lambda x: (-x[1], x[0]))[:k]]

# ------------------------------ Facts ---------------------------------

def _compose_facts(form: Dict[str, Any], struct: Dict[str, Any]) -> Dict[str, Any]:
    """
    Compose immutable input facts we allow the model to restate/rephrase.
    We DO NOT invent experiences or institutions here—only pass through.
    """
    education = [{
        "type": e.get("type",""),
        "program": e.get("program",""),
        "university": e.get("university",""),
        "period": e.get("period",""),
        "grade": e.get("grade",""),
        "gpa": e.get("gpa","")
    } for e in (struct.get("education") or [])]

    work = [{
        "title": w.get("title",""),
        "company": w.get("company",""),
        "period": w.get("period",""),
        "bullets": w.get("bullets", [])
    } for w in (struct.get("work") or [])]

    facts = {
        "full_name": (form.get("fullName") or "").strip(),
        "target_role": (form.get("jobTitle") or "").strip(),
        "education": education,
        "work": work,
        "skills": struct.get("skills", []),
        "achievements": struct.get("achievements", []),
        "sports": struct.get("sports", []),
        "job_description": (form.get("jobDescription") or "").strip(),
        "why_fit": (form.get("whyFit") or "").strip(),
        "jd_keywords": _jd_keywords(form.get("jobDescription",""))
    }
    return facts

# --------------------------- Tier targets -----------------------------

def _tier_targets(tier: int) -> Tuple[int, int, int]:
    """
    Tier → (max_sentences, hard_word_cap, min_sentences)
    ✅ UPDATED: Increased word counts
    """
    if tier <= 0:
        # Tier 0 (Concise): ~60 words max (was 40)
        return (3, 60, 1)
    if tier == 1:
        # Tier 1 (Standard): ~110 words max (was 75)
        return (5, 110, 3)
    # Tier 2 (Detailed): ~160 words max (was 95)
    return (7, 160, 4)

# ---------------------- Opener bans and variants ----------------------

# Global opener ban list (regex-first-token matches)
_FORBIDDEN_OPENERS = [
    "Enthusiastic", "Dynamic", "Motivated professional",
    "Professional with a focus", "With a strong focus",
    "Passionate about", "Results-driven professional",
    "As a ",                 # avoid "As a Marketing Associate, ..."
    "A .* skilled in"        # avoid "A Marketing Associate skilled in ..."
]

def _opening_variants(role: str, kws: List[str], tier: int, tone_crisp: bool) -> List[str]:
    """
    Provide viable opening sentences tailored by tier and flavored with JD keywords.
    We vary sentence rhythm and avoid templatey phrasing.
    """
    role = (role or "professional").strip()
    kw1 = kws[0] if kws else ""
    kw2 = kws[1] if len(kws) > 1 else ""
    out: List[str] = []

    if tier <= 0:
        if kw1:
            out.append(f"{role.title()} focused on {kw1}.")
        out.append(f"Early-career {role} seeking opportunities.")
        out.append(f"{role.title()} targeting relevant roles.")
        if kw2:
            out.append(f"{role.title()} with exposure to {kw1} and {kw2}.")
        return out

    if tier == 1:
        if kw1 and kw2:
            out.append(f"{role.title()} applying {kw1} and {kw2} to deliver reliable outcomes.")
        out.append(f"{role.title()} known for clear communication and dependable execution.")
        out.append(f"{role.title()} combining structured problem solving with team collaboration.")
        if kw1:
            out.append(f"{role.title()} experienced in {kw1}, committed to steady delivery.")
        return out

    # Tier 2: value-forward, confident, but not buzzwordy
    if kw1 and kw2:
        out.append(f"Blends data-informed judgement with creative execution across {kw1} and {kw2}.")
    if kw1:
        out.append(f"Combines analytical thinking with practical delivery in {kw1}.")
    out.append(f"Translates goals into measurable progress through clear communication and ownership.")
    out.append(f"Brings structure, curiosity, and initiative to complex, collaborative work.")
    if tone_crisp:
        out.append(f"Balances speed with clarity to land work that others can build on.")
    return out

def _pick_opening(role: str, kws: List[str], tier: int, tone_crisp: bool, salt: str = "") -> str:
    """
    Deterministically pick an opening from the variant pool to avoid repetition across runs.
    Hash includes role/kws/tier and a salt (e.g., user name) for variety per user.
    """
    variants = _opening_variants(role, kws, tier, tone_crisp)
    if not variants:
        return f"{(role or 'professional').title()} targeting relevant opportunities."
    h = hashlib.sha1(("|".join([role, ",".join(kws), str(tier), salt])).encode()).hexdigest()
    idx = int(h[:8], 16) % len(variants)
    return variants[idx]

# ---------------------------- Prompts ---------------------------------

def _system_prompt() -> str:
    """
    System instruction for the model. Emphasizes fresh opening, hard caps,
    and prohibits buzzwords and templated starts.
    """
    return (
        "You are an expert resume writer. Rewrite the PROFILE fully in new words.\n"
        "Rules:\n"
        "- Do NOT reuse templatey openings (e.g., 'Enthusiastic', 'Dynamic', 'Motivated professional', 'As a ...', 'A [role] skilled in ...'). Start fresh.\n"
        "- Preserve meaning (role intent, strengths, education); do not invent experiences.\n"
        "- Obey the exact sentence-count and hard word-cap provided.\n"
        "- Professional, global English. No buzzword spam.\n"
        "- Avoid repeating the same concept twice in different words.\n"
        "- Output JSON only: {\"profile\": \"...\"}.\n"
    )

def _user_prompt(scaffold: List[str], max_sentences: int, hard_cap: int,
                 jd_keywords: List[str], why_fit: str, forbid: List[str], seed: str) -> str:

    """
    User content is a JSON payload that includes:
    - the scaffold of sentences (content-level guide, not phrasing to copy)
    - exact caps
    - soft style notes and banned openers
    - a 'seed' for mild determinism
    """
    payload = {
        "instruction": {
            "rewrite": "Rewrite into a cohesive FIRST-PERSON resume profile paragraph with a strong, role-relevant opening and specific skills grounded in the user’s data.",
            "max_sentences": max_sentences,
            "hard_word_cap": hard_cap,
            "style_notes": [
                "Professional, natural, global English",
                "No invented facts; avoid employer names unless provided",
                "Prefer specific, factual strengths over generic soft-skill lists (avoid 'hard-working, motivated' without evidence).",
                "If the user has measurable outcomes (percentages, time saved, volume handled), include ONE short impact phrase.",
                "Keep it 3–5 sentences maximum, clean and ATS-friendly.",
                "Use FIRST-PERSON implied voice (no 'this individual', no 'he/she', no name repetition).",
                "Start with a clear professional identity based on the user’s background (role/field + strengths).",
                "Include 4–7 concrete skills/tools pulled from the user data (software, methods, tools, platforms, or domains).",
                "Prefer specific, factual strengths over generic soft-skill lists (avoid 'hard-working, motivated' without evidence).",
                "If the user has measurable outcomes (percentages, time saved, volume handled), include ONE short impact phrase.",
                "Keep it 3–5 sentences maximum, clean and ATS-friendly.",
                "Prefer present-tense capability statements",
                "Avoid verb stacking and duplicate concepts",
                "Vary rhythm; avoid repetitive clauses",
                "Avoid repeating the same concept twice in different words.",
                "Avoid repeating full education history here; at most mention the highest current study in one short phrase if it adds value."
            ],

            "align_with_jd_keywords": jd_keywords or [],

            "candidate_why_fit": (why_fit or "").strip(),
            "use_candidate_why_fit": bool((why_fit or "").strip()),

            "forbidden_openers": forbid,
            "seed": seed
        },
        "scaffold_sentences": scaffold
    }
    return json.dumps(payload, ensure_ascii=False)


# ------------------------- Tier scaffolding ---------------------------

def _scaffold_profile(tier: int, facts: Dict[str, Any],
                      tone_crisp: bool, tone_quantify: bool) -> List[str]:
    """
    Generate a *content* scaffold (NOT phrasing) that the model will reword.
    We keep this readable and tier-specific so fallback is also acceptable.
    """
    role = facts.get("target_role") or "professional"
    kws = facts.get("jd_keywords", []) or []

    # Education one-liner if available
    edu_line = ""
    if facts.get("education"):
        e0 = facts["education"][0]
        bits = []
        if e0.get("type"):       bits.append(e0["type"])
        if e0.get("program"):    bits.append(e0["program"])
        if e0.get("university"): bits.append(f"({e0['university']})")
        edu_line = " ".join(bits).strip()

    strengths = "clear communication, structured problem solving, and attention to detail"
    if tone_crisp:
        strengths = "crisp communication, structured problem solving, and bias for action"

    opener = _pick_opening(role, kws, tier, tone_crisp, salt=facts.get("full_name","") + role)

    sents: List[str] = []
    sents.append(opener if opener.endswith((".", "!", "?")) else (opener + "."))

    if tier <= 0:
        # short, factual
        sents.append(f"Strengths include {strengths}.")
        return sents

    if tier == 1:
        # balanced: include strengths + education + outcome orientation
        sents.append(f"Strengths include {strengths}.")
        if edu_line:
            sents.append(f"Educational foundation: {edu_line}.")
        sents.append("Applies data-driven insights and practical problem solving to deliver value.")
        if tone_quantify:
            sents.append("Comfortable tying work to measurable outcomes and iterative improvements.")
        return sents

    # tier 2: richest articulation
    sents.append(f"Strengths include {strengths}.")
    if edu_line:
        sents.append(f"Educational foundation: {edu_line}.")
    sents.append("Combines data-informed decision making with creative problem solving.")
    if tone_quantify:
        sents.append("Recognized for contributions that support measurable business outcomes.")
    sents.append("Committed to continuous learning, growth, and pragmatic innovation.")
    return sents

# ----------------------------- Validation -----------------------------

def _validate(text: str, max_sentences: int, hard_cap: int, min_sentences: int) -> Tuple[bool, str]:
    """
    Enforce sentence cap, hard word cap, terminal punctuation, and minimum
    sentence count. Returns (ok, fixed_text_or_reason).
    """
    text = _normalize_spaces(text)
    if not text:
        return (False, "empty")

    # Sentence cap
    sents = _sentences_of(text)
    if len(sents) > max_sentences:
        text = " ".join(sents[:max_sentences])
        sents = _sentences_of(text)

    # Hard word cap
    text = _truncate_words(text, hard_cap)

    # Ensure final punctuation
    if not re.search(r"[.!?]$", text):
        text += "."

    # Minimum sentence check
    if len(sents) < min_sentences:
        return (False, "too few sentences")

    return (True, text)

# ------------------------------ Class ---------------------------------

class ProfileRewriter:
    """
    Public API:
      rewrite(form, struct, tier, tone_crisp, tone_quantify) -> str|None

    - `form`: raw form submission (strings)
    - `struct`: pre-parsed structured resume (lists/strings)
    - `tier`: 0 (short), 1 (balanced), 2 (rich)
    - `tone_crisp`: if True, prefers concise/decisive phrasings for strengths
    - `tone_quantify`: if True, allows mention of measurable outcomes
    """

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
        self.model = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.client = None
        if self.api_key and OpenAI:
            try:
                self.client = OpenAI(api_key=self.api_key)
            except Exception:
                # If client fails to init, fall back silently.
                self.client = None

    # ------------------------- Online Compose -------------------------

    def _compose_online(self, scaffold: List[str], facts: Dict[str, Any],
                        max_sents: int, hard_cap: int,
                        tier: int, tone_crisp: bool,
                        temperature: float = 0.6) -> Optional[str]: # <--- ✅ UPDATED THIS
        """
        Call the OpenAI API to get a JSON profile, then post-process it with
        opener guard + style cleanup + validation. Returns final string or None.
        """
        if not self.client:
            return None

        sys = _system_prompt()
        seed = hashlib.md5(("|".join(scaffold) + "|" + facts.get("full_name","") + "|" + facts.get("target_role","")).encode()).hexdigest()[:8]
        usr = _user_prompt(
            scaffold,
            max_sents,
            hard_cap,
            facts.get("jd_keywords", []),
            facts.get("why_fit", ""),
            _FORBIDDEN_OPENERS,
            seed
        )


        # up to 2 attempts in case constraints are ignored
        for _ in range(2):
            try:
                rsp = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": sys},
                        {"role": "user",   "content": usr}
                    ],
                    response_format={"type": "json_object"},
                    temperature=temperature,  # <--- ✅ UPDATED THIS
                    presence_penalty=0.2 if tier==0 else (0.4 if tier==1 else 0.6),
                    frequency_penalty=0.4 if tier==0 else (0.6 if tier==1 else 0.8),
                    timeout=20,
                )
                raw = rsp.choices[0].message.content or "{}"
                data = json.loads(raw)
                prof = (data.get("profile") or "").strip()

                # ---------- Opener Guard ----------
                # If model accidentally used a banned opener, swap only the first sentence.
                for bad in _FORBIDDEN_OPENERS:
                    if re.match(rf"^{bad}", prof):
                        parts = _sentences_of(prof)
                        opener = _pick_opening(
                            facts.get("target_role",""),
                            facts.get("jd_keywords",[]),
                            tier, tone_crisp,
                            salt=facts.get("full_name","") + (facts.get("target_role","") or "")
                        )
                        fresh = opener if opener.endswith((".", "!", "?")) else opener + "."
                        prof = _safe_join_sentences([fresh] + parts[1:], max_sents)
                        break

                # ---------- Style De-dup ----------
                # Replace common repeated concept pairs
                prof = re.sub(
                    r"\bdata[- ]informed decision making\b.*?\bcreative problem solving\b\.",
                    "Combines data-informed decision making with practical execution.",
                    prof, flags=re.IGNORECASE
                )
                prof = re.sub(
                    r"\bclear communication\b.*?\bstructured problem solving\b",
                    "clear communication and structured problem solving",
                    prof, flags=re.IGNORECASE
                )

                # ---------- Global Polish ----------
                prof = cleanup_paragraph(prof)
                prof = proofread_paragraph(prof)

                # ---------- Final Validation ----------
                ok, fixed = _validate(prof, max_sents, hard_cap, min_sentences=max(1, 1 if tier==0 else (3 if tier==1 else 4)))
                if ok:
                    return fixed

                time.sleep(0.25)  # small backoff before retry
            except Exception:
                time.sleep(0.35)
                continue

        return None

    # -------------------------- Fallback Path -------------------------

    def _compose_fallback(self, scaffold: List[str], max_sents: int, hard_cap: int,
                          min_sents: int) -> str:
        """
        Deterministic fallback if the API is unavailable.
        Joins scaffold, cleans up, proofreads (if available), and validates.
        """
        joined = _safe_join_sentences(scaffold, max_sents)
        joined = cleanup_paragraph(joined)
        joined = proofread_paragraph(joined)
        ok, fixed = _validate(joined, max_sents, hard_cap, min_sents)
        return fixed if ok else joined

    # --------------------------- Public API ---------------------------

    def rewrite(self, form: Dict[str, Any], struct: Dict[str, Any],
                tier: int, tone_crisp: bool, tone_quantify: bool,
                temperature: float = 0.6) -> Optional[str]: # <--- ✅ UPDATED THIS
        """
        Orchestrates the full profile rewrite flow:
          1) Build facts + scaffold (tier-aware)
          2) Online generate (if available) w/ opener guard + cleanup
          3) Fallback (scaffold → cleanup → proofread → validate)
        """
        # 1) Gather immutable facts from inputs
        facts = _compose_facts(form, struct)

        # 2) Determine hard caps by tier
        max_sents, hard_cap, min_sents = _tier_targets(tier)

        # 3) Build content scaffold (tier-aware)
        scaffold = _scaffold_profile(tier, facts, tone_crisp, tone_quantify)

        # 4) Online path: attempt to compose via API (if configured)
        prof = self._compose_online(scaffold, facts, max_sents, hard_cap, tier, tone_crisp, temperature=temperature) # <--- ✅ UPDATED THIS
        if prof:
            return prof

        # 5) Fallback path: deterministic, polished scaffold
        return self._compose_fallback(scaffold, max_sents, hard_cap, min_sents)