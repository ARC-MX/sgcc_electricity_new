"""Read the account selector on 95598's balance and usage pages."""
import time

from playwright.sync_api import TimeoutError as PlaywrightTimeout

import vue_state
from sgcc_session import FetchStopped, VISIBLE_PROMPT_FN, check_prompt


# The option label can be a customer name. Element UI exposes the actual
# account number as option.value and the selected number as select.value.
# Restrict the lookup to the household selector, never the billing year.
ACCOUNT_STATE = f"""(expected) => {{
    if (({VISIBLE_PROMPT_FN})().blocked ||
        location.pathname === '/osgweb/login') return {{prompt: true}};
    const root = document.querySelector('.houseNum');
    const select = root?.querySelector('.el-select');
    const vm = select?.__vue__;
    const number = value => String(value ?? '').match(/(?:^|\\D)(\\d{{13}})(?!\\d)/)?.[1];
    const ids = (vm?.options || []).filter(o => !o.disabled && !o.groupDisabled)
        .map(o => number(o.value) || number(o.label)).filter(Boolean);
    const label = [...(root?.querySelectorAll('li') || [])]
        .find(el => el.innerText.includes('用电户号'));
    const selected = number(vm?.value);
    const displayed = number(label?.innerText);
    if (selected && displayed && selected !== displayed) return false;
    const current = selected || displayed || number(select?.querySelector('input')?.value);
    if (!current || (expected && current !== expected)) return false;
    // A selected value can appear before Element UI registers its options.
    // Only pages without a selector may fall back to the single visible ID.
    if (select && (vm?.loading || !ids.includes(current))) return false;
    const rows = root.parentElement?.__vue__?.dataLists;
    if (Array.isArray(rows) && rows.some(row => {{
        const id = number(row?.consNo_dst);
        return id && !row.disabled && !vm?.options?.some(o => number(o.value) === id);
    }})) return false;
    return {{current, ids: [...new Set(ids.length ? ids : [current])]}};
}}"""


def account_state(page, expected=None, timeout=30000):
    try:
        state = page.wait_for_function(ACCOUNT_STATE, arg=expected, timeout=timeout).json_value()
        if state.get("prompt"):
            check_prompt(page)
            raise FetchStopped("国网登录状态发生变化，暂停抓取")
        return state
    except PlaywrightTimeout as exc:
        check_prompt(page)
        raise FetchStopped("未能确认当前用电户号，已停止本轮抓取") from exc


def select_account(page, user_id):
    state = account_state(page)
    if state["current"] == user_id:
        return False
    page.locator(".houseNum .el-select .el-input__inner").first.click(timeout=5000)
    options = page.locator(".el-select-dropdown__item:visible:not(.is-disabled)")
    options.first.wait_for(timeout=5000)
    for option in options.all():
        if option.evaluate("""(el, id) => String(el.__vue__?.value) === id ||
                (!el.__vue__?.value && el.innerText.trim() === id)""", user_id):
            option.click(timeout=5000)
            account_state(page, expected=user_id)
            return True
    raise FetchStopped("未找到指定用电户号，跳过该户")


class RangeUnavailable(FetchStopped):
    """The site has not returned a 30-day window."""


def wait_for_usage(page, user_id, *, previous=None, require_full=False, timeout=15000):
    """Wait for a consistent snapshot, not just a change of selection.

    The yearly/monthly and daily queries finish independently. When their
    payloads lack IDs, require both to change after switching accounts.
    """
    deadline = time.monotonic() + timeout / 1000
    while True:
        components = vue_state.selected_vue_data(page, previous)
        owners = vue_state.usage_owners(components)
        usage = vue_state.normalize_usage(components)
        if owners - {user_id}:
            reason = "用电量或账单户号不一致"
        elif any(component.get("stale") for component in components):
            reason = "未确认切户后年度、月度和日数据均已刷新"
        elif not usage["daily"] or usage["yearly_usage"] is None or not usage["months"]:
            reason = "用电量数据尚未完整加载"
        elif require_full and not vue_state.has_month_range(components):
            reason = "未确认近30天查询范围"
        else:
            account_state(page, expected=user_id)
            return components, usage

        if time.monotonic() >= deadline:
            account_state(page, expected=user_id)
            # On the initial page only, allow the existing DOM fallback.
            if owners - {user_id}:
                raise FetchStopped(reason)
            if require_full:
                raise RangeUnavailable(reason)
            if previous is None:
                return components, usage
            raise FetchStopped(reason)
        page.wait_for_timeout(250)
