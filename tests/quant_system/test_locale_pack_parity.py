"""Offline parity checks for external dashboard locale packs (`quant_system/dashboard/locales/*.json`)."""

from __future__ import annotations

import json
from pathlib import Path

LOCALES_DIR = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard" / "locales"
EXPECTED_LANGS = ("de", "es", "fr", "ja", "ko")


NON_PACK_RULE_FILES = frozenset({"en_backend_rules"})


def test_locale_packs_have_identical_keys_and_non_empty_values() -> None:
    files = sorted(p for p in LOCALES_DIR.glob("*.json") if p.stem not in NON_PACK_RULE_FILES)
    assert [p.stem for p in files] == list(EXPECTED_LANGS), (
        f"expected locale packs {EXPECTED_LANGS}, found {[p.stem for p in files]}"
    )
    en_rules = LOCALES_DIR / "en_backend_rules.json"
    assert en_rules.is_file()
    rules_payload = json.loads(en_rules.read_text(encoding="utf-8"))
    assert isinstance(rules_payload, dict) and isinstance(rules_payload.get("steps"), list) and len(rules_payload["steps"]) > 0

    loaded: dict[str, dict] = {}
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict), f"{path.name} root must be a JSON object"
        assert set(payload.keys()) == {"lang", "keys", "phrases"}, (
            f"{path.name} has unexpected top-level keys: {sorted(set(payload.keys()) - {'lang', 'keys', 'phrases'})}"
        )
        assert payload["lang"] == path.stem, f"{path.name} lang={payload['lang']!r} != {path.stem!r}"
        assert isinstance(payload["keys"], dict) and len(payload["keys"]) > 0, f"{path.name} keys must be non-empty dict"
        assert isinstance(payload["phrases"], dict) and len(payload["phrases"]) > 0, (
            f"{path.name} phrases must be non-empty dict"
        )

        empty_keys = [k for k, v in payload["keys"].items() if not isinstance(v, str) or not v.strip()]
        assert not empty_keys, f"{path.name} has invalid/empty keys values: {empty_keys[:10]}"

        empty_phrases = [k for k, v in payload["phrases"].items() if not isinstance(v, str) or not v.strip()]
        assert not empty_phrases, f"{path.name} has invalid/empty phrases values: {empty_phrases[:10]}"

        loaded[path.stem] = payload

    ref_lang = EXPECTED_LANGS[0]
    ref_keys = set(loaded[ref_lang]["keys"].keys())
    assert len(ref_keys) >= 982, f"unexpectedly small locale key count: {len(ref_keys)}"

    for lang in EXPECTED_LANGS[1:]:
        lang_keys = set(loaded[lang]["keys"].keys())
        missing = sorted(ref_keys - lang_keys)
        extra = sorted(lang_keys - ref_keys)
        assert not missing and not extra, (
            f"{lang}.json keys mismatch vs {ref_lang}.json: missing={missing[:10]}, extra={extra[:10]}"
        )


def test_risk_center_phrases_covered_in_all_locale_packs() -> None:
    import re

    rc_js = (LOCALES_DIR.parent / "risk_center.js").read_text(encoding="utf-8")
    en_phrases = sorted({en for _, en in re.findall(r"_L\('([^']*)',\s*'([^']*)'\)", rc_js)})
    assert len(en_phrases) >= 80
    for lang in EXPECTED_LANGS:
        payload = json.loads((LOCALES_DIR / f"{lang}.json").read_text(encoding="utf-8"))
        phrases = payload["phrases"]
        missing = [p for p in en_phrases if p not in phrases]
        assert not missing, f"{lang}.json missing risk_center phrases: {missing[:12]}"
