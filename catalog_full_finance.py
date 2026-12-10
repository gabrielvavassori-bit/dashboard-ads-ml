"""Bounded server-side check using the dashboard's existing financial model.

A successful margin check is NOT a verified two-offer price proposal. Commercial,
stock, promotion and competitiveness proofs must still be supplied separately.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import time
import unicodedata
from functools import lru_cache


class QuoteGap(ValueError):
    """A material input or runtime proof is unavailable."""


def _number(value, *, maximum=100_000_000, gap="financial_numeric_input_missing"):
    if type(value) not in (int, float) or not 0 <= value <= maximum or not math.isfinite(value):
        raise QuoteGap(gap)
    return float(value)


def _sku_key(value):
    return re.sub(" +", " ", unicodedata.normalize("NFKC", value).strip()).upper()


def _sku_value(mapping, sku):
    if not isinstance(mapping, dict):
        raise QuoteGap("financial_sku_profile_missing")
    matches = [value for key, value in mapping.items() if isinstance(key, str) and _sku_key(key) == _sku_key(sku)]
    if len(matches) != 1:
        raise QuoteGap("financial_sku_profile_ambiguous_or_missing")
    return matches[0]


def _verified_receipt(payload, secret):
    receipt, signature = payload.get("receipt"), payload.get("receipt_signature")
    if not isinstance(receipt, dict) or not isinstance(signature, str) or not re.fullmatch("[a-f0-9]{64}", signature):
        raise QuoteGap("official_receipt_missing")
    key = hmac.new(secret.encode("utf-8"), b"catalog-full-financial-receipt-v1", hashlib.sha256).digest()
    try:
        if "receipt_payload" in payload:
            serialized = payload["receipt_payload"]
            if not isinstance(serialized, str) or not 0 < len(serialized) <= 128_000:
                raise QuoteGap("official_receipt_invalid")
            raw = serialized.encode("utf-8")
        else:
            raw = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        raise QuoteGap("official_receipt_invalid") from None
    if not hmac.compare_digest(hmac.new(key, raw, hashlib.sha256).hexdigest(), signature):
        raise QuoteGap("official_receipt_signature_invalid")
    if "receipt_payload" in payload:
        try:
            signed_receipt = json.loads(raw)
        except (ValueError, RecursionError):
            raise QuoteGap("official_receipt_invalid") from None
        if not isinstance(signed_receipt, dict) or signed_receipt != receipt:
            raise QuoteGap("official_receipt_payload_mismatch")
        # Use the authenticated representation, never the caller's numeric types.
        receipt = signed_receipt
    if (receipt.get("schema_version") != "catalog-full-receipt/v1"
            or receipt.get("source") != "mercado_livre_live_quote"
            or receipt.get("client_id") != payload["client_id"]
            or receipt.get("seller_id") != payload["seller_id"]
            or receipt.get("currency_id") != "BRL"
            or not isinstance(receipt.get("sku"), str) or not receipt["sku"].strip()
            or not isinstance(receipt.get("item_id"), str) or not re.fullmatch(r"MLB\d+", receipt["item_id"])):
        raise QuoteGap("official_receipt_binding_invalid")
    issued, expires = receipt.get("observed_at"), receipt.get("expires_at")
    now = time.time()
    if (type(issued) is not int or type(expires) is not int or issued > now + 120
            or expires <= now or not 0 < expires - issued <= 600):
        raise QuoteGap("official_receipt_expired_or_invalid")
    quote = receipt.get("receipt_quote")
    if not isinstance(quote, dict) or quote.get("available") is not True:
        raise QuoteGap("official_receipt_unavailable")
    values = {name: _number(quote.get(name)) for name in (
        "price", "sale_fee", "shipping_cost", "rebate", "receipt_before_cost_tax")}
    if values["price"] <= 0 or abs(values["receipt_before_cost_tax"] - (
            values["price"] - values["sale_fee"] - values["shipping_cost"] + values["rebate"])) > .010001:
        raise QuoteGap("official_receipt_amounts_inconsistent")
    return receipt


@lru_cache(maxsize=1)
def _existing_model():
    # The versioned UI remains the single formula source. No fiscal/fee table is
    # reimplemented here; exact function anchors fail closed if that API changes.
    source = Path(__file__).with_name("gerar_dashboard_ads_ml.py").read_text(encoding="utf-8")
    fragments = []
    for first, last in (("    function promotionEffectivePrice(", "    function promotionDiscountBreakdown("),
                        ("    function promotionDifalValue(", "    function promotionMarginCell(")):
        if source.count(first) != 1 or source.count(last) != 1:
            raise QuoteGap("financial_model_source_unavailable")
        fragments.append(source[source.index(first):source.index(last)].replace("{{", "{").replace("}}", "}"))
    constants = re.findall(r"    const financeDifalDoubleBaseStates = new Set\([^\n]+;", source)
    if len(constants) != 1:
        raise QuoteGap("financial_model_source_unavailable")
    model = constants[0] + "\n" + "\n".join(fragments)
    return model, hashlib.sha256(model.encode()).hexdigest()


_NODE_RUNNER = r"""
const fs = require('node:fs'), vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const code = 'const input=JSON.parse(input_json); const financeProfile=input.profile;\n'
  + input.model + '\nJSON.stringify(promotionFinancialResult(input.row,input.item))';
const result = vm.runInNewContext(code, {input_json: JSON.stringify(input.data)},
  {timeout: 300, contextCodeGeneration: {strings: false, wasm: false}});
process.stdout.write(result);
"""


def _model_fiscal_inputs(fiscal):
    """Forward only explicit SKU inputs; never use UI/legacy account defaults."""
    regime = fiscal.get("taxRegime")
    if regime == "simple":
        return {"taxRegime": regime, "simpleTaxRate": _number(fiscal.get("simpleTaxRate"), maximum=100)}
    if regime not in ("real", "presumed"):
        raise QuoteGap("financial_regime_not_yet_supported")
    values = {"taxRegime": regime}
    if regime == "presumed":
        values["presumedTaxRate"] = _number(fiscal.get("presumedTaxRate"), maximum=100,
                                             gap="presumed_tax_rate_missing_or_invalid")
    for name in ("ipiInputRate", "icmsInputRate", "pisCofinsInputRate",
                 "ipiOutputRate", "icmsOutputRate", "pisCofinsOutputRate"):
        values[name] = _number(fiscal.get(name), maximum=100, gap="detailed_fiscal_rate_missing_or_invalid")
    if fiscal.get("costBasis") not in ("gross", "net"):
        raise QuoteGap("cost_basis_missing_or_invalid")
    values["costBasis"] = fiscal["costBasis"]
    states = "AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO".split()
    if fiscal.get("originState") not in states or fiscal.get("destinationState") not in states:
        raise QuoteGap("fiscal_states_missing_or_invalid")
    if fiscal.get("saleType") not in ("b2b", "b2c"):
        raise QuoteGap("sale_type_missing_or_invalid")
    if (fiscal.get("difalStatus") not in ("enabled", "disabled")
            or type(fiscal.get("difalEnabled")) is not bool
            or fiscal["difalEnabled"] != (fiscal["difalStatus"] == "enabled")):
        raise QuoteGap("difal_decision_missing_or_conflicting")
    for name in ("originState", "destinationState", "saleType", "difalEnabled"):
        values[name] = fiscal[name]
    if values["difalEnabled"]:
        values["destinationIcmsRate"] = _number(fiscal.get("destinationIcmsRate"), maximum=99.999999,
                                                gap="destination_icms_missing_or_invalid")
    if type(fiscal.get("freightCreditEnabled")) is not bool:
        raise QuoteGap("freight_credit_decision_missing")
    values["freightCreditEnabled"] = fiscal["freightCreditEnabled"]
    if values["freightCreditEnabled"] and regime != "real":
        raise QuoteGap("freight_credit_regime_incompatible")
    if values["freightCreditEnabled"]:
        values["freightIcmsCreditRate"] = _number(fiscal.get("freightIcmsCreditRate"), maximum=100,
                                                  gap="freight_credit_rate_missing_or_invalid")
    if (any(values[name] > 0 for name in ("ipiInputRate", "icmsInputRate", "pisCofinsInputRate"))
            or values["freightCreditEnabled"]) and fiscal.get("evidenceStatus") != "document_confirmed":
        raise QuoteGap("purchase_credit_documentation_missing")
    return values


def _sku_profile_revision(profile, sku):
    inputs = {"cost": _sku_value(profile.get("costBySku"), sku),
              "fiscal": _sku_value(profile.get("fiscalBySku"), sku)}
    raw = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def check_receipt_pair(profile, payload, secret, render_slot, *, read_current_profile):
    """Evaluate exactly two bound offers; never release a partial pair or prices."""
    try:
        envelopes = payload.get("offer_receipts")
        if (not isinstance(envelopes, list) or len(envelopes) != 2
                or any(key in payload for key in ("receipt", "receipt_signature", "receipt_payload"))):
            raise QuoteGap("two_offer_receipts_required")
        receipts = []
        for envelope in envelopes:
            if (not isinstance(envelope, dict)
                    or envelope.get("client_id") != payload["client_id"]
                    or envelope.get("seller_id") != payload["seller_id"]):
                raise QuoteGap("two_offer_account_binding_invalid")
            receipts.append(_verified_receipt(envelope, secret))
        if receipts[0]["item_id"] == receipts[1]["item_id"]:
            raise QuoteGap("two_distinct_offers_required")
        checks = [check_receipt_margin(profile, envelope, secret, render_slot,
                                      read_current_profile=read_current_profile) for envelope in envelopes]
        if any(check.get("evaluated") is not True for check in checks):
            return {"evaluated": False, "data_gaps": sorted({
                gap for check in checks if check.get("evaluated") is not True
                for gap in check.get("data_gaps", [])})}
        current_profile = read_current_profile()
        for envelope, receipt, check in zip(envelopes, receipts, checks):
            if _sku_profile_revision(current_profile, receipt["sku"]) != check["financial_input_revision"]:
                raise QuoteGap("financial_inputs_changed_during_evaluation")
            _verified_receipt(envelope, secret)
        return {"evaluated": True, "margin_eligible": all(check["margin_eligible"] for check in checks),
                "offers": [{"item_id": receipt["item_id"], **check} for receipt, check in zip(receipts, checks)],
                "data_gaps": ["commercial_quote_context_pending"]}
    except QuoteGap as exc:
        return {"evaluated": False, "data_gaps": [str(exc)]}
    except (ValueError, TypeError, KeyError, RecursionError):
        return {"evaluated": False, "data_gaps": ["financial_model_unavailable"]}


def check_receipt_margin(profile, payload, secret, render_slot, *, read_current_profile):
    """Return only a margin verdict, never a price or a financial certification."""
    try:
        receipt = _verified_receipt(payload, secret)
        sku = receipt["sku"]
        cost = _number(_sku_value(profile.get("costBySku"), sku))
        fiscal = _sku_value(profile.get("fiscalBySku"), sku)
        if not isinstance(fiscal, dict):
            raise QuoteGap("financial_regime_not_yet_supported")
        minimum = _number(fiscal.get("minimumMarginPercent"), maximum=100,
                          gap="minimum_margin_missing_or_invalid")
        if fiscal.get("icmsStDecision") not in {"included_in_cost", "out_of_scope"}:
            raise QuoteGap("purchase_tax_treatment_missing")
        if fiscal.get("evidenceStatus") not in {"user_informed", "document_confirmed"}:
            raise QuoteGap("financial_input_origin_missing")
        fiscal_inputs = _model_fiscal_inputs(fiscal)
        input_revision = _sku_profile_revision(profile, sku)
        model, revision = _existing_model()
        node = shutil.which("node")
        if not node:
            raise QuoteGap("financial_model_runtime_unavailable")
        if not render_slot.acquire(blocking=False):
            raise QuoteGap("financial_model_busy")
        try:
            # Only the matching SKU enters the VM, not the account's cost history.
            data = {"profile": {"costBySku": {sku: cost}, "fiscalBySku": {sku: fiscal_inputs}},
                    "item": {"sku": sku}, "row": {"price": receipt["receipt_quote"]["price"],
                                                      "receipt_quote": receipt["receipt_quote"]}}
            process = subprocess.run([node, "--max-old-space-size=32", "-e", _NODE_RUNNER],
                                     input=json.dumps({"model": model, "data": data}, allow_nan=False),
                                     capture_output=True, text=True, encoding="utf-8", timeout=3, check=True)
            result = json.loads(process.stdout)
        finally:
            render_slot.release()
        if result.get("available") is not True or type(result.get("margin")) not in (int, float) or not math.isfinite(result["margin"]):
            raise QuoteGap("financial_model_result_unavailable")
        if _sku_profile_revision(read_current_profile(), sku) != input_revision:
            raise QuoteGap("financial_inputs_changed_during_evaluation")
        # A receipt valid on entry may expire while the external model runs.
        # Revalidate its original deadline; never renew it from completion time.
        _verified_receipt(payload, secret)
        return {"evaluated": True, "margin_eligible": result["margin"] + 1e-9 >= minimum,
                "model_revision": revision, "financial_input_revision": input_revision,
                "data_gaps": ["commercial_quote_context_pending"]}
    except QuoteGap as exc:
        return {"evaluated": False, "data_gaps": [str(exc)]}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, RecursionError):
        return {"evaluated": False, "data_gaps": ["financial_model_unavailable"]}
