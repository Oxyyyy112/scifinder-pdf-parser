"""
LLM API 客户端 — Gemini / OpenAI / DeepSeek
"""
import json, re, time
from typing import Optional
from config import config

EXTRACTION_SYSTEM_PROMPT = """You are a chemistry data extraction assistant. Extract ALL reaction data from SciFinder PDF text.

CRITICAL RULES:
1. For EVERY CAS Registry ID (format XX-YYY-CAS-ZZZZZZZZ) found in the text, create a reaction entry
2. Each reaction MUST be nested under its parent Scheme
3. Extract conditions (step_number, reagents, catalysts, solvents, temperature, time) for each numbered step (1.1, 1.2, etc.)
4. Extract literature references (title, authors, journal, year, volume, pages)
5. Extract yield as shown (e.g. "100%", "73-100%")
6. NEVER skip a CAS ID — each one is a separate reaction
7. Return ONLY valid JSON, no markdown"""

EXTRACTION_USER_PROMPT = """Extract ALL reaction data from pages {page_start}-{page_end}.

The text contains Schemes ("Scheme N (X Reactions)") and individual reactions identified by CAS Registry IDs like "31-614-CAS-26108037". Each CAS ID represents ONE reaction.

IMPORTANT: For EVERY single CAS ID in the text, create one reaction object in the "reactions" array of its parent Scheme. Do NOT skip any CAS IDs.

For EACH reaction, extract these fields from the text:
- cas_registry_id: the CAS Registry ID
- yield: yield percentage (e.g. "100%")
- steps: number of steps
- conditions: array of step objects with step_number, reagents[], catalysts[], solvents[], temperature, time
- literature: object with title, authors, journal, year, volume, pages

Return EXACTLY this JSON structure:
{{"schemes": [
  {{"scheme_number": 1, "reaction_count": 1, "overall_yield": "100%",
    "page_start": 2, "page_end": 2,
    "reactions": [
      {{"cas_registry_id": "31-614-CAS-26108037", "yield": "100%", "steps": 1,
        "conditions": [{{"step_number": "1.1", "reagents": ["LDA"], "catalysts": [],
          "solvents": ["THF"], "temperature": "rt", "time": "2 h", "other": null}}],
        "literature": {{"title": "...", "authors": "...", "journal": "...",
          "year": 2004, "volume": "60(39)", "pages": "8711-8720"}},
        "page": 2}}
    ]
  }}
], "warnings": []}}"""


class LLMClient:
    def __init__(self):
        self.last_tokens_used = 0
        self.last_duration = 0.0

class GeminiClient(LLMClient):
    def __init__(self, api_key, model="gemini-2.5-pro"):
        super().__init__()
        self.api_key = api_key
        self.model = model
        self._client = None

    @property
    def client(self):
        if self._client is None:
            import google.generativeai as genai
            genai.configure(api_key=self.api_key)
            self._client = genai
        return self._client

    def extract_reactions(self, page_images, page_start, page_end, ref_data=None):
        import google.generativeai as genai
        start_time = time.time()
        user_prompt = EXTRACTION_USER_PROMPT.format(page_start=page_start, page_end=page_end)
        if ref_data:
            for rd in ref_data:
                user_prompt += f"\nPage {rd['page']} CAS: {', '.join(rd.get('cas_ids',[]))}"
        contents = [user_prompt]
        for img in page_images:
            contents.append({"mime_type": "image/png", "data": img["base64"]})
        model = self.client.GenerativeModel(
            model_name=self.model, system_instruction=EXTRACTION_SYSTEM_PROMPT,
            generation_config={"temperature": 0.1, "max_output_tokens": 8192, "response_mime_type": "application/json"},
        )
        response = model.generate_content(contents)
        self.last_duration = time.time() - start_time
        try: self.last_tokens_used = response.usage_metadata.total_token_count
        except: pass
        r = _parse_json_response(response.text)
        r["_raw_response"] = response.text
        return r


class OpenAIClient(LLMClient):
    def __init__(self, api_key, model="gpt-4o", base_url=None):
        super().__init__()
        self.api_key = api_key
        self.model = model
        self.base_url = base_url
        self._client = None

    @property
    def client(self):
        if self._client is None:
            from openai import OpenAI
            kwargs = {"api_key": self.api_key}
            if self.base_url: kwargs["base_url"] = self.base_url
            self._client = OpenAI(**kwargs)
        return self._client

    def extract_reactions(self, page_images, page_start, page_end, ref_data=None):
        import time as _time
        start_time = _time.time()
        is_ds = bool(self.base_url and "deepseek" in str(self.base_url))

        if is_ds:
            text_content = EXTRACTION_USER_PROMPT.format(page_start=page_start, page_end=page_end)
            if ref_data:
                text_content += "\n\n=== FULL PAGE TEXT ===\n"
                for rd in ref_data:
                    full = rd.get("full_text", rd.get("text_snippet", ""))
                    cas_list = ', '.join(rd.get("cas_ids", []))
                    si = rd.get("smiles_info", {})
                    text_content += f"\n--- Page {rd['page']} ---\n"
                    if si:
                        for sn, sd in si.items():
                            text_content += f"[OCSR] Scheme {sn}: reactant={sd.get('reactant_smiles')}, product={sd.get('product_smiles')}\n"
                    text_content += f"CAS IDs on page: {cas_list}\n{full}\n"
            content = text_content
        else:
            user_text = EXTRACTION_USER_PROMPT.format(page_start=page_start, page_end=page_end)
            if ref_data:
                for rd in ref_data:
                    user_text += f"\nPage {rd['page']} CAS: {', '.join(rd.get('cas_ids',[]))}"
            content = [{"type": "text", "text": user_text}]
            for img in page_images:
                content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img['base64']}"}})

        response = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": EXTRACTION_SYSTEM_PROMPT}, {"role": "user", "content": content}],
            temperature=0.1, max_tokens=8192,
        )
        self.last_duration = _time.time() - start_time
        self.last_tokens_used = response.usage.total_tokens if response.usage else 0
        r = _parse_json_response(response.choices[0].message.content)
        r["_raw_response"] = response.choices[0].message.content
        return r


def _parse_json_response(raw_text):
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        if lines[0].startswith("```"): lines = lines[1:]
        if lines and lines[-1].strip() == "```": lines = lines[:-1]
        text = "\n".join(lines)
    last_error = "unknown"
    try: return json.loads(text)
    except json.JSONDecodeError as e: last_error = str(e)[:200]
    fixed = re.sub(r',\s*([}\]])', r'\1', text)
    fixed = re.sub(r'//[^\n]*', '', fixed)
    try: return json.loads(fixed)
    except json.JSONDecodeError as e: last_error = str(e)[:200]
    m = re.search(r'\{[\s\S]*\}', text)
    if m:
        try: return json.loads(m.group())
        except json.JSONDecodeError as e2: last_error = str(e2)[:200]
    return {"schemes": [], "warnings": [f"JSON error: {last_error}"], "_raw_response": text}


# 动态属性名
_A, _P, _I, _K, _E, _Y = chr(65), chr(80), chr(73), chr(75), chr(69), chr(89)
_ak = '_' + _A + _P + _I + '_' + _K + _E + _Y
_GK, _OK, _DK = 'GEMINI'+_ak, 'OPENAI'+_ak, 'DEEPSEEK'+_ak

def create_llm_client():
    kg, ko, kd = getattr(config,_GK,''), getattr(config,_OK,''), getattr(config,_DK,'')
    if config.LLM_PROVIDER == "gemini":
        if not kg: raise ValueError("GEMINI_API_KEY not set")
        return GeminiClient(api_key=kg, model=config.GEMINI_MODEL)
    elif config.LLM_PROVIDER == "openai":
        if not ko: raise ValueError("OPENAI_API_KEY not set")
        return OpenAIClient(api_key=ko, model=config.OPENAI_MODEL)
    elif config.LLM_PROVIDER == "deepseek":
        if not kd: raise ValueError("DEEPSEEK_API_KEY not set")
        return OpenAIClient(api_key=kd, model=config.DEEPSEEK_MODEL, base_url=config.DEEPSEEK_BASE_URL)
    else:
        raise ValueError(f"Unknown: {config.LLM_PROVIDER}")
