"""Vue状态注入辅助工具，用于读取95598页面数据。

向浏览器注入JavaScript，扫描所有DOM元素查找__vue__属性，
从Vue组件实例中提取结构化数据。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional


SELECTED_VUE_DATA_SCRIPT = """
previous => {
// Keep only weak references in this page, never persist browser objects.
const capture = previous === 'capture';
const before = capture ? new WeakSet() : previous;
const clone = (value) => {
  try { return JSON.parse(JSON.stringify(value)); } catch (e) { return null; }
};
const wantedKeys = [
  'mixinGetYuEdata',
  'consInfoobj',
  'consInfo',
  'electric',
  'powerData',
  'mothData',
  'tableData',
  'tableData_t',
  'sevenEleList',
  'sevenEleList_t',
  'new_sevenEleList',
  'tariffC',
  'start',
  'end',
  'queryYear',
  'activeName',
  'billNumberList',
  'BillList',
  'billList',
  'billMonth',
  'NewtotalBillProvince',
  'optionalYearArray',
  'selectYear',
  'listData'
];
const result = Array.from(document.querySelectorAll('*'))
  .map((el, index) => {
    const vm = el.__vue__;
    if (!vm) return null;
    const data = {};
    let stale = false;
    wantedKeys.forEach((key) => {
      if (!Object.prototype.hasOwnProperty.call(vm, key)) return;
      const value = vm[key];
      if (before && value) {
        // Compare response objects, not consumption numbers. Two different
        // accounts may have identical readings, including zero.
        let rows = [];
        if (key === 'powerData' || key === 'tableData_t') {
          rows = [value.dataInfo, ...(value.mothEleList || [])];
        } else if (['sevenEleList','new_sevenEleList','tableData','mothData','billList'].includes(key)
                   && Array.isArray(value)) {
          rows = value;
        }
        for (const row of rows) {
          if (!row || typeof row !== 'object') continue;
          if (capture) before.add(row);
          else if (before.has(row)) {
            // Old secondary tables must not supply details for the new account.
            if (key === 'powerData' || key === 'sevenEleList') stale = true;
            return;
          }
        }
      }
      if (!capture) data[key] = clone(value);
    });
    if (!stale && !Object.keys(data).length) return null;
    return {
      stale,
      index,
      tag: el.tagName,
      id: el.id || '',
      className: String(el.className || '').slice(0, 160),
      text: (el.innerText || el.textContent || '').trim().slice(0,500),
      data
    };
  })
  .filter(Boolean);
return capture ? before : result;
}
"""


def capture_usage(page):
    """Keep the previous account's response references until the switch completes."""
    return page.evaluate_handle(SELECTED_VUE_DATA_SCRIPT, "capture")


def selected_vue_data(page, previous=None) -> list[dict[str, Any]]:
    """执行JS脚本，从当前页面提取Vue状态数据。"""
    return page.evaluate(SELECTED_VUE_DATA_SCRIPT, previous) or []


def normalize_user_info(components: list[dict[str, Any]]) -> dict[str, Any]:
    """从Vue状态中提取用户信息（姓名、地址）。"""
    cons = _first_data_value(components, "consInfoobj") or _first_data_value(components, "consInfo") or {}
    if not isinstance(cons, dict):
        cons = {}
    return {
        "user_name": cons.get("consName") or cons.get("custName") or "",
        "address": cons.get("elecAddr") or cons.get("addr") or "",
        "user_id": cons.get("consNo") or cons.get("consId") or "",
    }


def normalize_balance(components: list[dict[str, Any]]) -> dict[str, Any]:
    """从Vue状态中提取应交金额（应交金额）。"""
    candidates = [value for value in _data_values(components, "mixinGetYuEdata")
                  if isinstance(value, dict) and value]
    raw = next((value for value in candidates
                if any(value.get(key) not in (None, "")
                       for key in ("consNo_dst", "consNo", "historyOwe"))),
               candidates[0] if candidates else {})
    return {
        "as_of": raw.get("amtTime"),
        "amount_due": _safe_float(raw.get("historyOwe")),
        "user_id": raw.get("consNo_dst") or raw.get("consNo"),
    }


def _daily_rows(components):
    """Use one parent list. Join a detail table only if all valid days agree."""
    def tables(key):
        for values in _data_values(components, key):
            if isinstance(values, list):
                rows = [r for r in values if isinstance(r, dict) and r.get("day") and "dayElePq" in r]
                if rows:
                    yield rows

    def totals(rows):
        return {day: _safe_float(row["dayElePq"]) for day, row in rows.items()
                if _safe_float(row["dayElePq"]) is not None}

    end = _iso_day(_first_data_value(components, "end"))
    reference = date.fromisoformat(end) if end else date.today()
    by_day = {}
    dates = {}
    for key in ("sevenEleList", "tableData", "new_sevenEleList"):
        for table in tables(key):
            candidate = {}
            for row in table:
                day = _iso_day(row["day"])
                if not day:
                    label = str(row["day"]).strip().replace("/", "-")
                    if not re.fullmatch(r"\d{2}-\d{2}", label):
                        continue
                    day = dates.get(label)
                    if not by_day:
                        year = reference.year - (label > reference.strftime("%m-%d"))
                        day = _iso_day(f"{year}-{label}")
                if day:
                    candidate[day] = row
            if not candidate:
                continue
            if not by_day:
                by_day = candidate
                dates = {day[5:]: day for day in by_day}
            elif totals(candidate) == totals(by_day) and all(
                    row.get("thisVPq") is not None for day, row in candidate.items()
                    if _safe_float(row["dayElePq"]) is not None):
                by_day.update({day: row for day, row in candidate.items() if day in by_day})
                return _dated_rows(by_day)
            if key == "sevenEleList":
                break
    return _dated_rows(by_day)


def _dated_rows(rows):
    return [dict(row, day=day) for day, row in sorted(rows.items(), reverse=True)]


def _iso_day(value):
    text = str(value or "").strip().replace("/", "-")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


_USAGE_PAYLOAD_KEYS = (
    "powerData", "tableData_t", "sevenEleList", "sevenEleList_t",
    "tableData", "new_sevenEleList", "mothData", "billList",
)


def usage_owners(components):
    """Collect plain meter IDs. consNo can also contain an opaque value."""
    owners = set()
    for component in components:
        data = component.get("data") or {}
        for key in ("consInfo", "consInfoobj"):
            obj = data.get(key)
            if not isinstance(obj, dict):
                continue
            for item in (obj, obj.get("dataInfo") or {}):
                for field in ("consNo_dst", "consNo"):
                    value = str(item.get(field) or "").strip()
                    if re.fullmatch(r"\d{13}", value):
                        owners.add(value)
        for key in _USAGE_PAYLOAD_KEYS:
            if key in data:
                owners |= _payload_owner_ids(data.get(key))
    bill_id = normalize_bill_detail(components).get("user_id")
    if re.fullmatch(r"\d{13}", str(bill_id)):
        owners.add(str(bill_id))
    return owners


def has_month_range(components):
    # Missing readings still count towards the range returned by the server.
    rows = _daily_rows(components)
    if not rows:
        return False
    span = date.fromisoformat(rows[0]["day"]) - date.fromisoformat(rows[-1]["day"])
    # Some portal responses include both endpoints of a 30-day interval.
    return span.days in (29, 30)


def usage_complete(components, usage, user_id, require_full=False):
    """Return True only when the snapshot is fully attributable to user_id."""
    if usage_owners(components) - {user_id}:
        return False
    if any(component.get("stale") for component in components):
        return False
    if not usage["daily"] or usage["yearly_usage"] is None or not usage["months"]:
        return False
    if require_full and not has_month_range(components):
        return False
    return True


def _payload_owner_ids(value):
    """Collect plain meter IDs embedded in a single Vue payload."""
    ids = set()
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for field in ("consNo_dst", "consNo"):
                candidate = str(item.get(field) or "").strip()
                if re.fullmatch(r"\d{13}", candidate):
                    ids.add(candidate)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return ids


def has_unattributed_usage(components, user_id):
    """Check whether any usage payload lacks an explicit owner marker."""
    for component in components:
        data = component.get("data") or {}
        for key in _USAGE_PAYLOAD_KEYS:
            value = data.get(key)
            if value in (None, {}, []):
                continue
            if _payload_owner_ids(value) != {user_id}:
                return True
    return False


def normalize_usage(components: list[dict[str, Any]]) -> dict[str, Any]:
    """从Vue状态中提取用电量数据（年度汇总、月度、每日分时）。"""
    power_data = next((data for key in ("powerData", "tableData_t")
                       for data in _data_values(components, key)
                       if isinstance(data, dict) and data.get("dataInfo")), {})
    info = power_data.get("dataInfo") or {}
    month_rows = power_data.get("mothEleList") or _first_data_value(components, "mothData") or []

    daily_rows = _daily_rows(components)

    return {
        "year": str(info.get("year") or _first_data_value(components, "queryYear") or ""),
        "yearly_usage": _safe_float(info.get("totalEleNum")),
        "yearly_charge": _safe_float(info.get("totalEleCost")),
        "recent_total_usage": _safe_float(_first_data_value(components, "tariffC")),
        "daily_range": {
            "start": _first_data_value(components, "start"),
            "end": _first_data_value(components, "end"),
        },
        "months": [_normalize_usage_month(row) for row in month_rows if isinstance(row, dict)],
        "daily": [day for row in daily_rows if isinstance(row, dict) and (day := _normalize_daily_row(row))],
        "raw": power_data,
    }


def normalize_bill_detail(components: list[dict[str, Any]]) -> dict[str, Any]:
    """从Vue状态中提取月度账单详情，含分时电价明细。"""
    bills = _first_data_value(components, "billList")
    bill = bills[0] if isinstance(bills, list) and bills else {}
    if not isinstance(bill, dict):
        bill = {}
    basic = bill.get("basicInfo") or {}
    pv_qty = (bill.get("pvQtyList") or [{}])[0]
    return {
        "month": _normalize_ym(bill.get("ym")),
        "user_id": basic.get("consNo"),
        "begin_date": basic.get("begDate"),
        "end_date": basic.get("endDate"),
        "usage": _safe_float(basic.get("monthPq")),
        "charge": _safe_float(basic.get("monthAmt")),
        "year_usage": _safe_float(basic.get("yearPq")),
        "year_charge": _safe_float(basic.get("yearAmt")),
        "valley_usage": _safe_float(pv_qty.get("valQty")),
        "flat_usage": _safe_float(pv_qty.get("flatQty")),
        "peak_usage": _safe_float(pv_qty.get("peakQty")),
        "tip_usage": _safe_float(pv_qty.get("sharpQty")),
        "raw": bill,
    }


def _first_data_value(components: list[dict[str, Any]], key: str) -> Any:
    for component in components:
        data = component.get("data") or {}
        if key in data:
            return data[key]
    return None


def _data_values(components: list[dict[str, Any]], key: str) -> list[Any]:
    return [(component.get("data") or {}).get(key) for component in components if key in (component.get("data") or {})]


def _normalize_usage_month(row: dict[str, Any]) -> dict[str, Any]:
    total = _safe_float(row.get("monthEleNum"))
    charge = _safe_float(row.get("monthEleCost"))
    return {
        "month": _normalize_ym(row.get("month")),
        "total_usage": total,
        "total_charge": charge,
        "begin_date": row.get("begDate"),
        "end_date": row.get("endDate"),
        "meter_read_time": row.get("mrDate"),
        "is_max": bool(row.get("max")),
    }


def _normalize_daily_row(row: dict[str, Any]) -> Optional[dict[str, Any]]:
    date = str(row.get("day") or "").strip()
    if not date:
        return None
    total = _safe_float(row.get("dayElePq"))
    if total is None:
        return None
    return {
        "date": date,
        "total_usage": total,
        "valley_usage": _safe_float(row.get("thisVPq")),
        "flat_usage": _safe_float(row.get("thisNPq")),
        "peak_usage": _safe_float(row.get("thisPPq")),
        "tip_usage": _safe_float(row.get("thisTPq")),
    }


def _normalize_ym(value: Any) -> str:
    text = str(value or "").strip().replace("/", "-")
    if len(text) == 6 and text.isdigit():
        return f"{text[:4]}-{text[4:]}"
    if len(text) >= 7:
        return text[:7]
    return text


def _safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        text = str(value).strip()
        if text in ("", "-", "—", "None"):
            return default
        return float(text)
    except (TypeError, ValueError):
        return default
