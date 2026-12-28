"""Read the account selector on 95598's balance and usage pages."""
import logging
import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

import vue_state
from page_guard import FetchStopped, VISIBLE_PROMPT_FN, check_prompt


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
    const optionId = option => number(option?.value) || number(option?.label);
    const optionIds = (vm?.options || []).filter(o => !o.disabled && !o.groupDisabled)
        .map(optionId).filter(Boolean);
    const ids = optionIds;
    const label = [...(root?.querySelectorAll('li') || [])]
        .find(el => el.innerText.includes('用电户号'));
    const selected = number(vm?.value) || optionId(vm);
    const displayed = number(label?.innerText);
    if (selected && displayed && selected !== displayed) return false;
    const current = selected || displayed || number(select?.querySelector('input')?.value);
    if (!current || (expected && current !== expected)) return false;
    // A selected value can appear before Element UI registers its options.
    // Only pages without a selector may fall back to the single visible ID.
    const rows = root.parentElement?.__vue__?.dataLists;
    if (select) {{
        if (vm?.loading || !optionIds.includes(current)) return false;
        if (Array.isArray(rows) && rows.some(row => {{
            const id = number(row?.consNo_dst);
            return id && !row.disabled && !vm?.options?.some(o => optionId(o) === id);
        }})) return false;
    }} else if (Array.isArray(rows)) {{
        const available = rows.filter(row => !row.disabled)
            .map(row => number(row?.consNo_dst)).filter(Boolean);
        if (available.length && !available.includes(current)) return false;
    }}
    return {{current, ids: [...new Set(ids.length ? ids : [current])]}};
}}"""


def _page_diagnostic(page):
    try:
        info = page.evaluate("""() => {
            const root = document.querySelector('.houseNum');
            const select = root?.querySelector('.el-select');
            const vm = select?.__vue__;
            return {
                path: location.pathname,
                ready: document.readyState,
                houseNum: !!root,
                select: !!select,
                loading: !!vm?.loading,
                options: (vm?.options || []).length,
            };
        }""") or {}
        return f"path={info.get('path')} ready={info.get('ready')} " \
               f"houseNum={info.get('houseNum')} select={info.get('select')} " \
               f"loading={info.get('loading')} options={info.get('options')}"
    except Exception as exc:
        return f"diagnostic unavailable: {type(exc).__name__}"


def account_state(page, expected=None, timeout=30000):
    deadline = time.monotonic() + timeout / 1000
    while True:
        remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
        try:
            state = page.wait_for_function(
                ACCOUNT_STATE, arg=expected, timeout=remaining_ms).json_value()
            if state.get("prompt"):
                check_prompt(page)
                raise FetchStopped("国网登录状态发生变化，暂停抓取")
            return state
        except PlaywrightTimeout as exc:
            check_prompt(page)
            logging.warning("未能确认当前用电户号: %s", _page_diagnostic(page))
            raise FetchStopped("未能确认当前用电户号，已停止本轮抓取") from exc
        except PlaywrightError as exc:
            message = str(exc).lower()
            if ("execution context was destroyed" not in message
                    and "cannot find context" not in message):
                raise
            if time.monotonic() >= deadline:
                logging.warning("页面导航中断未能确认用电户号: %s", _page_diagnostic(page))
                raise FetchStopped("页面导航中断，未能确认当前用电户号") from exc
            page.wait_for_timeout(300)


def select_account(page, user_id):
    state = account_state(page)
    if state["current"] == user_id:
        return False
    page.locator(".houseNum .el-select .el-input__inner").first.click(timeout=5000)
    options = page.locator(".el-select-dropdown__item:visible:not(.is-disabled)")
    options.first.wait_for(timeout=5000)
    for option in options.all():
        if option.evaluate(r"""(el, id) => {
            const number = value => String(value ?? '').match(/(?:^|\D)(\d{13})(?!\d)/)?.[1];
            return [el.__vue__?.value, el.__vue__?.label, el.innerText]
                .some(value => number(value) === id);
        }""", user_id):
            option.click(timeout=5000)
            account_state(page, expected=user_id)
            return True
    raise FetchStopped("未找到指定用电户号，跳过该户")


class RangeUnavailable(FetchStopped):
    """The site has not returned a 30-day window."""


def wait_for_usage(page, user_id, *, previous=None, require_full=False,
                   require_owned=False, timeout=15000):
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
        elif require_owned and vue_state.has_unattributed_usage(components, user_id):
            reason = "未确认切户后用电数据归属"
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
