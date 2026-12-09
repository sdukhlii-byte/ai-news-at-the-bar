"""OpenAI chat calls (stdlib) with cost accounting, a per-run cap and a monthly budget kept on the volume."""
import json, time, urllib.request, urllib.error
from . import config, db

class QuotaError(RuntimeError):
    """OpenAI has no credits or is rate-limited. Temporary: retry later, not counted as a failed attempt."""

class BudgetError(RuntimeError):
    """Our own cap reached (run or month). No more LLM calls."""

def price(model):
    return config.PRICES.get(model, (5.0, 0.5, 30.0))   # unknown model: price it as the expensive one

def cost(model, usage):
    pin, pcached, pout = price(model)
    inp = usage.get("prompt_tokens", 0) or 0
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
    outp = usage.get("completion_tokens", 0) or 0
    return inp, cached, outp, ((inp - cached) * pin + cached * pcached + outp * pout) / 1e6

class Run:
    """One pipeline run: tracks its own spend and refuses calls above its cap or the monthly budget."""
    def __init__(self, name, cap_usd):
        self.name, self.cap, self.spent, self.calls = name, cap_usd, 0.0, 0

    def check(self, est_usd=0.0):
        if self.spent + est_usd > self.cap:
            raise BudgetError(f"run cap ${self.cap:.2f} reached (spent ${self.spent:.3f}, next call est ${est_usd:.3f})")
        m = db.month_spend()
        if m + est_usd >= config.MONTHLY_BUDGET_USD:
            raise BudgetError(f"monthly budget ${config.MONTHLY_BUDGET_USD:.0f} reached (spent ${m:.2f})")

    def chat_json(self, model, system, user, reasoning=None, max_out=None):
        pin, _, pout = price(model)
        est_in = (len(system) + len(user)) // 3
        max_out = max_out or config.MAX_OUTPUT_TOKENS
        # expected cost of this call (input + about 40% of the output ceiling) must fit the caps
        self.check((est_in * pin + max_out * 0.4 * pout) / 1e6)
        body = {"model": model, "response_format": {"type": "json_object"}, "max_completion_tokens": max_out,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if reasoning: body["reasoning_effort"] = reasoning
        r = _post("chat/completions", body)
        inp, cached, outp, usd = cost(model, r.get("usage") or {})
        self.spent += usd; self.calls += 1
        db.add_spend(self.name, model, inp, cached, outp, usd)
        print(f"[llm] {self.name} {model} in={inp} out={outp} ${usd:.4f} run=${self.spent:.3f}")
        txt = r["choices"][0]["message"].get("content") or "{}"
        try:
            return json.loads(txt)
        except json.JSONDecodeError:
            s, e = txt.find("{"), txt.rfind("}")
            return json.loads(txt[s:e + 1])

QUOTA_CODES = ("insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached")

def _post(path, body, timeout=900, retries=2):
    if not config.OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY is not set")
    for attempt in range(retries + 1):
        req = urllib.request.Request("https://api.openai.com/v1/" + path, data=json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + config.OPENAI_API_KEY, "Content-Type": "application/json"})
        try:
            return json.load(urllib.request.urlopen(req, timeout=timeout))
        except urllib.error.HTTPError as e:
            raw = config.redact(e.read().decode("utf-8", "replace"))[:400]
            code = ""
            try: code = (json.loads(raw).get("error") or {}).get("code") or ""
            except Exception: pass
            if e.code == 429 and code in QUOTA_CODES:
                raise QuotaError(f"openai quota: {code}")
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(10 * (attempt + 1)); continue
            if e.code == 429:
                raise QuotaError(f"openai 429: {raw[:200]}")
            raise RuntimeError(f"openai {path} {e.code}: {raw}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries: time.sleep(10); continue
            raise RuntimeError(f"openai {path} network: {e}")

def ping():
    """Tiny call to see whether the key has credits. Returns 'ok' or the quota error text."""
    r = Run("ping", 0.01)
    try:
        r.chat_json(config.FAST_MODEL, 'Reply with JSON {"ok":true}.', "ping", reasoning="low", max_out=200)
        return "ok"
    except QuotaError as e:
        return str(e)
