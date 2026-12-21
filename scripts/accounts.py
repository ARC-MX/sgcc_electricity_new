"""Read the account selector on 95598's balance and usage pages."""
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from sgcc_session import FetchStopped, LoginRequired


# The option label can be a customer name. Element UI exposes the actual
# account number as option.value and the selected number as select.value.
# Restrict the lookup to the household selector, never the billing year.
ACCOUNT_STATE = r"""(expected) => {
    const root = document.querySelector('.houseNum');
    const select = root?.querySelector('.el-select');
    const vm = select?.__vue__;
    const number = value => String(value ?? '').match(/(?:^|\D)(\d{13})(?!\d)/)?.[1];
    const ids = (vm?.options || []).filter(o => !o.disabled && !o.groupDisabled)
        .map(o => number(o.value) || number(o.label)).filter(Boolean);
    const label = [...(root?.querySelectorAll('li') || [])]
        .find(el => el.innerText.includes('用电户号'));
    const selected = number(vm?.value);
    const displayed = number(label?.innerText);
    if (selected && displayed && selected !== displayed) return false;
    const current = selected || displayed || number(select?.querySelector('input')?.value);
    if (!current || (expected && current !== expected)) return false;
    if (ids.length && !ids.includes(current)) return false;
    return {current, ids: [...new Set(ids.length ? ids : [current])]};
}"""


def account_state(page, expected=None, timeout=30000):
    try:
        return page.wait_for_function(ACCOUNT_STATE, arg=expected, timeout=timeout).json_value()
    except PlaywrightTimeout as exc:
        body = page.locator("body").inner_text(timeout=3000)
        if "安全验证" in body or "RK001" in body:
            raise LoginRequired("国网要求安全验证，暂停本轮抓取，请在官网完成验证") from exc
        if "/osgweb/login" in page.url:
            raise LoginRequired("国网登录失效，扫码模式请运行 python3 sgcc_session.py") from exc
        raise FetchStopped("未能确认当前用电户号，已停止本轮抓取") from exc


def select_account(page, user_id):
    state = account_state(page)
    if state["current"] == user_id:
        return
    page.locator(".houseNum .el-select .el-input__inner").first.click(timeout=5000)
    options = page.locator(".el-select-dropdown__item:visible:not(.is-disabled)")
    options.first.wait_for(timeout=5000)
    for option in options.all():
        if option.evaluate("""(el, id) => String(el.__vue__?.value) === id ||
                (!el.__vue__?.value && el.innerText.trim() === id)""", user_id):
            option.click(timeout=5000)
            account_state(page, expected=user_id)
            return
    raise FetchStopped("未找到指定用电户号，跳过该户")
