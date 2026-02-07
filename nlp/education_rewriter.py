# nlp/education_rewriter.py
from __future__ import annotations

import os, json, re
from typing import Optional, List

try:
    from openai import OpenAI
except Exception:
    OpenAI = None


def _system_prompt() -> str:
    return (
        "You are an expert resume editor. Rewrite EDUCATION details (thesis/research/coursework notes) into crisp, job-relevant wording.\n"
        "Rules:\n"
        "- Preserve meaning; DO NOT invent coursework, projects, tools, awards, or grades.\n"
        "- If targeting context is provided, emphasize the most relevant parts using JD keywords naturally.\n"
        "- Keep it short: 1 sentence (<=22 words) unless the input clearly needs 2 short sentences.\n"
        "- Professional, global English; no buzzword spam.\n"
        "Output JSON only: {\"text\": \"...\"}."
    )


def _user_prompt(
    text: str,
    *,
    target_role: str = "",
    job_description: str = "",
    why_fit: str = "",
    jd_keywords: Optional[List[str]] = None,
) -> str:
    return json.dumps(
        {
            "text": (text or "").strip(),
            "targeting": {
                "target_role": (target_role or "").strip(),
                "job_description": (job_description or "").strip(),
                "why_fit": (why_fit or "").strip(),
                "jd_keywords": jd_keywords or [],
            },
            "constraints": {"prefer_sentences": 1, "max_words": 22},
        },
        ensure_ascii=False,
    )


def _cleanup(txt: str) -> str:
    txt = re.sub(r"\s{2,}", " ", (txt or "").strip())
    txt = re.sub(r"[.]{2,}$", ".", txt)
    if txt and not re.search(r"[.!?]$", txt):
        txt += "."
    words = txt.split()
    if len(words) > 28:
        txt = " ".join(words[:28]).rstrip(",;:.! ") + "."
    return txt


class EducationRewriter:
    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-4o-mini"):
        self.model = model
        self.client = None
        key = api_key or os.getenv("OPENAI_API_KEY")
        if key and OpenAI:
            try:
                self.client = OpenAI(api_key=key)
            except Exception:
                self.client = None

    def rewrite_text(
        self,
        text: str,
        *,
        target_role: str = "",
        job_description: str = "",
        why_fit: str = "",
        jd_keywords: Optional[List[str]] = None,
    ) -> str:
        if not (text or "").strip():
            return ""

        if not self.client:
            return _cleanup(text)

        try:
            rsp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": _system_prompt()},
                    {
                        "role": "user",
                        "content": _user_prompt(
                            text,
                            target_role=target_role,
                            job_description=job_description,
                            why_fit=why_fit,
                            jd_keywords=jd_keywords,
                        ),
                    },
                ],
                response_format={"type": "json_object"},
                temperature=0.5,
                timeout=15,
            )
            raw = rsp.choices[0].message.content or "{}"
            data = json.loads(raw)
            out = data.get("text") or text
            return _cleanup(out)
        except Exception:
            return _cleanup(text)
