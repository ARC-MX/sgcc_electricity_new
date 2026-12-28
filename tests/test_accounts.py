"""Offline Playwright fixtures. Run with PYTHONPATH=scripts python -m unittest discover -s tests."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PltTimeout
from playwright.sync_api import sync_playwright

import accounts
import main
import page_guard
from accounts import FetchStopped, RangeUnavailable, account_state, select_account, wait_for_usage
from captcha_playwright import (
    LOGIN_AUTH_EVENT_HOOK_INIT_JS,
    get_login_auth_event_seq,
    get_login_auth_events,
)
from const import BALANCE_URL, LOGIN_URL
from data_fetcher import DataFetcher
from sensor_updator import SensorUpdator
from vue_state import (
    capture_usage,
    has_month_range,
    normalize_balance,
    normalize_usage,
    usage_owners,
)

FIRST = "1000000000001"
SECOND = "1000000000002"


def readings(uid, value, day="2026-01-01"):
    return {"consInfo": {"consNo_dst": uid},
            "powerData": {"dataInfo": {"totalEleNum": value},
                          "mothEleList": [{"month": "202601", "monthEleNum": value}]},
            "sevenEleList": [{"day": day, "dayElePq": value}]}


class AccountsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_content("""
            <div class="el-select"><input value="2026"></div>
            <div class="houseNum"><div class="el-select">
                <input class="el-input__inner" value="住宅">
            </div></div>
            <ul>
                <li class="el-select-dropdown__item">2026</li>
                <li class="el-select-dropdown__item">住宅</li>
                <li class="el-select-dropdown__item">住宅</li>
            </ul>
            <script>
                const selector = document.querySelector('.houseNum .el-select');
                const options = [...document.querySelectorAll('li')];
                const values = ['2026','1000000000001','1000000000002'];
                options.forEach((e,i) => {
                    e.__vue__ = {value: values[i]};
                    e.onclick = () => selector.__vue__.value = values[i];
                });
                selector.__vue__ = {value: values[1], options: [
                    options[2].__vue__, options[1].__vue__, options[2].__vue__,
                    {value:'1000000000003', disabled:true}, {value:'2026'}
                ]};
            </script>
        """)

    def test_pending_verification_blocks_account_state(self):
        # Hidden or non-modal text on a logged-in page must not false-positive.
        self.page.evaluate("""() => {
            document.body.insertAdjacentHTML('beforeend',
                '<div class="el-dialog__wrapper" style="display:none">安全验证</div>'
                + '<div style="opacity:0">安全验证</div>'
                + '<a href="#sec">安全验证</a>');
        }""")
        self.assertEqual(account_state(self.page)["current"], FIRST)
        # A visible verification modal must block immediately.
        self.page.evaluate(
            "document.body.insertAdjacentHTML('beforeend', '<div class=\"el-dialog__wrapper\">安全验证</div>')")
        with self.assertRaises(page_guard.VerificationRequired):
            account_state(self.page)

    def test_account_state_retries_after_navigation_error(self):
        page = Mock()
        handle = Mock()
        handle.json_value.return_value = {"current": FIRST, "ids": [FIRST]}
        page.wait_for_function.side_effect = [
            PlaywrightError("Execution context was destroyed, most likely because of a navigation."),
            handle,
        ]
        self.assertEqual(account_state(page), {"current": FIRST, "ids": [FIRST]})
        self.assertEqual(page.wait_for_function.call_count, 2)
        page.wait_for_timeout.assert_called_once_with(300)

    def test_select_by_value_not_order_or_label(self):
        self.assertEqual(account_state(self.page), {"current": FIRST, "ids": [SECOND, FIRST]})
        select_account(self.page, SECOND)
        self.assertEqual(account_state(self.page)["current"], SECOND)

    def test_missing_account_rejected(self):
        with self.assertRaises(FetchStopped):
            select_account(self.page, "1000000000009")
        self.assertEqual(account_state(self.page)["current"], FIRST)

    def test_unrelated_numbers_not_accepted(self):
        self.page.set_content("<div>1000000000001</div><div>安全验证</div>")
        with self.assertRaisesRegex(FetchStopped, "安全验证"):
            account_state(self.page, timeout=150)

    def test_wait_for_consistent_selected_and_displayed_account(self):
        self.page.evaluate("""() => {
            const label = document.createElement('li');
            label.textContent = '用电户号：1000000000002';
            document.querySelector('.houseNum').appendChild(label);
        }""")
        with self.assertRaises(FetchStopped):
            account_state(self.page, timeout=150)

    def test_single_account_label(self):
        self.page.set_content('<div class="houseNum"><li>用电户号：1000000000001</li></div>')
        self.assertEqual(account_state(self.page)["ids"], [FIRST])

    def test_single_account_label_with_parent_data_lists(self):
        self.page.set_content("""
            <div><div class="houseNum"><li>用电户号：1000000000001</li></div></div>
            <script>
                document.querySelector('.houseNum').parentElement.__vue__ = {
                    dataLists: [{consNo_dst: '1000000000001'}]
                };
            </script>
        """)
        self.assertEqual(account_state(self.page, timeout=500)["current"], FIRST)

    def test_account_option_label_matches_select_and_state(self):
        self.page.evaluate("""() => {
            const vm = selector.__vue__;
            const option = options[2].__vue__;
            option.value = 'opaque';
            option.label = '户号 1000000000002';
            options[2].onclick = () => vm.value = '1000000000002';
        }""")
        select_account(self.page, SECOND)
        self.assertEqual(account_state(self.page)["current"], SECOND)

    def test_diagnostics_do_not_log_page_content(self):
        self.page.set_content(
            '<div class="houseNum">张三 13800138000 上海市某路100号</div>')
        text = accounts._page_diagnostic(self.page)
        self.assertIn("houseNum=True", text)
        self.assertNotIn("张三", text)
        self.assertNotIn("13800138000", text)
        self.assertNotIn("上海市", text)

    def test_auth_events_use_seq_when_ring_buffer_truncates(self):
        self.page.evaluate(LOGIN_AUTH_EVENT_HOOK_INIT_JS)
        self.page.evaluate("""() => {
            for (let i = 0; i < 45; i++) {
                JSON.parse(JSON.stringify({code: 'RK1003', data: {}}));
            }
        }""")
        events = get_login_auth_events(self.page)
        self.assertEqual(len(events), 40)
        self.assertEqual(get_login_auth_event_seq(self.page), 45)
        self.assertEqual(events[-1]["seq"], 45)
        self.assertTrue(all(ev["seq"] > 5 for ev in events))
        self.assertNotIn("JSON.stringify =", LOGIN_AUTH_EVENT_HOOK_INIT_JS)

    def test_wait_for_options_after_selection_and_partial_registration(self):
        self.page.evaluate("""() => {
            const vm = selector.__vue__;
            const [b,a] = vm.options;
            selector.parentElement.parentElement.__vue__ = {
                dataLists: [{consNo_dst:a.value}, {consNo_dst:b.value}]};
            vm.options = [];
            setTimeout(() => vm.options.push(a), 80);
            setTimeout(() => vm.options.push(b), 220);
        }""")
        self.assertEqual(account_state(self.page, timeout=3000)["ids"], [FIRST, SECOND])

    def test_stale_bill_and_partial_refresh_are_rejected(self):
        self.page.evaluate("data => document.body.__vue__ = data", readings(FIRST, 10))
        prev = capture_usage(self.page)
        self.addCleanup(prev.dispose)
        select_account(self.page, SECOND)
        data = readings(SECOND, 20)
        data["billList"] = [{"ym": "202601", "basicInfo": {"consNo": FIRST}}]
        self.page.evaluate("""data => {
            data.sevenEleList = document.body.__vue__.sevenEleList;
            document.body.__vue__ = data;
        }""", data)
        with self.assertRaisesRegex(FetchStopped, "账单户号"):
            wait_for_usage(self.page, SECOND, previous=prev, timeout=0)
        self.page.evaluate("""() => {
            const data = document.body.__vue__;
            data.billList = [];
            data.sevenEleList[0].dayElePq = 10;
        }""")
        with self.assertRaisesRegex(FetchStopped, "刷新"):
            wait_for_usage(self.page, SECOND, previous=prev, timeout=0)

    def test_late_previous_account_daily_is_rejected_after_unsettled_switch(self):
        self.page.evaluate("""([a, daily, b]) => {
            a.sevenEleList = [];
            document.body.__vue__ = a;
            const click = options[2].onclick;
            options[2].onclick = () => {
                click();
                b.sevenEleList = [];
                document.body.__vue__ = b;
                setTimeout(() => { b.sevenEleList = daily; }, 20);
            };
        }""", [
            readings(FIRST, 10),
            [{"day": "2026-01-01", "dayElePq": 10}],
            readings(SECOND, 20),
        ])
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = self.page
        with patch("data_fetcher.wait_for_usage",
                   side_effect=lambda *a, **kw: wait_for_usage(*a, **kw, timeout=400)):
            with self.assertRaisesRegex(FetchStopped, "归属|未确认"):
                fetcher._usage_snapshot(SECOND)

    def _assert_late_owner_daily_rejected(self, previous):
        self.page.evaluate("""([a, daily, b]) => {
            document.body.__vue__ = a;
            options[2].onclick = () => {
                selector.__vue__.value = '1000000000002';
                b.sevenEleList = [];
                document.body.__vue__ = b;
                setTimeout(() => { b.sevenEleList = daily; }, 20);
            };
        }""", [
            previous,
            [{"day": "2026-01-01", "dayElePq": 10, "consNo_dst": FIRST}],
            readings(SECOND, 20),
        ])
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = self.page
        with patch("data_fetcher.wait_for_usage",
                   side_effect=lambda *a, **kw: wait_for_usage(*a, **kw, timeout=300)):
            with self.assertRaisesRegex(FetchStopped, "户号不一致"):
                fetcher._usage_snapshot(SECOND)

    def test_late_owner_daily_rejected_after_complete_previous_account(self):
        self._assert_late_owner_daily_rejected(readings(FIRST, 10))

    def test_late_owner_daily_rejected_after_partial_previous_account(self):
        previous = readings(FIRST, 10)
        previous["sevenEleList"] = []
        self._assert_late_owner_daily_rejected(previous)

    def test_late_owner_daily_rejected_after_empty_previous_account(self):
        self._assert_late_owner_daily_rejected(
            {"consInfo": {"consNo_dst": FIRST}, "powerData": {}, "sevenEleList": []})

    def test_explicit_owner_conflict_in_monthly_detail_rejected(self):
        self.page.evaluate("() => { selector.__vue__.value = '1000000000002'; }")
        self.page.evaluate("data => document.body.__vue__ = data", {
            "consInfo": {"consNo_dst": SECOND},
            "powerData": {
                "dataInfo": {"totalEleNum": 20},
                "mothEleList": [{"month": "202601", "monthEleNum": 20,
                                 "consNo_dst": FIRST}],
            },
            "sevenEleList": [{"day": "2026-01-01", "dayElePq": 20}],
        })
        with self.assertRaisesRegex(FetchStopped, "户号不一致"):
            wait_for_usage(self.page, SECOND, timeout=0)

    def test_30_day_query_rejects_explicit_owner_conflict(self):
        data = {
            "consInfo": {"consNo_dst": SECOND},
            "powerData": {
                "dataInfo": {"consNo_dst": SECOND, "totalEleNum": 20},
                "mothEleList": [{"month": "202601", "monthEleNum": 20,
                                 "consNo_dst": SECOND}],
            },
            "sevenEleList": [{"day": "2026-01-30", "dayElePq": 20,
                              "consNo_dst": SECOND}],
        }
        self.page.evaluate("""([data, other, target]) => {
            selector.__vue__.value = target;
            document.body.__vue__ = data;
            const tab = document.createElement('button');
            tab.id = 'tab-second';
            document.body.append(tab);
            tab.onclick = () => setTimeout(() => {
                const radio = document.createElement('label');
                radio.className = 'el-radio';
                radio.textContent = '近30天';
                radio.onclick = () => setTimeout(() => {
                    data.sevenEleList = Array.from({length: 30}, (_, i) => ({
                        day: `2026-01-${String(30 - i).padStart(2, '0')}`,
                        dayElePq: 20,
                        consNo_dst: i === 0 ? other : target
                    }));
                }, 60);
                document.body.append(radio);
            }, 40);
        }""", [data, FIRST, SECOND])
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = self.page

        def fast_wait(page, user_id, **kwargs):
            kwargs["timeout"] = min(kwargs.get("timeout", 15000), 400)
            return wait_for_usage(page, user_id, **kwargs)

        with patch.dict(os.environ, DAILY_FETCH_DAYS="30"), \
                patch("data_fetcher.wait_for_usage", side_effect=fast_wait):
            with self.assertRaisesRegex(FetchStopped, "户号不一致"):
                fetcher._usage_snapshot(SECOND)

    def test_30_day_query_keeps_require_owned_after_partial_switch(self):
        previous = readings(FIRST, 10)
        previous["sevenEleList"] = []
        current = {
            "consInfo": {"consNo_dst": SECOND},
            "powerData": {
                "dataInfo": {"consNo_dst": SECOND, "totalEleNum": 20},
                "mothEleList": [{"month": "202601", "monthEleNum": 20,
                                 "consNo_dst": SECOND}],
            },
            "sevenEleList": [{"day": "2026-01-30", "dayElePq": 20,
                              "consNo_dst": SECOND}],
        }
        self.page.evaluate("""([a, b]) => {
            document.body.__vue__ = a;
            const tab = document.createElement('button');
            tab.id = 'tab-second';
            document.body.append(tab);
            tab.onclick = () => setTimeout(() => {
                const radio = document.createElement('label');
                radio.className = 'el-radio';
                radio.textContent = '近30天';
                radio.onclick = () => setTimeout(() => {
                    b.sevenEleList = Array.from({length: 30}, (_, i) => ({
                        day: `2026-01-${String(30 - i).padStart(2, '0')}`,
                        dayElePq: 20
                    }));
                }, 60);
                document.body.append(radio);
            }, 40);
            options[2].onclick = () => {
                selector.__vue__.value = '1000000000002';
                document.body.__vue__ = b;
            };
        }""", [previous, current])
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = self.page

        def fast_wait(page, user_id, **kwargs):
            kwargs["timeout"] = min(kwargs.get("timeout", 15000), 400)
            return wait_for_usage(page, user_id, **kwargs)

        with patch.dict(os.environ, DAILY_FETCH_DAYS="30"), \
                patch("data_fetcher.wait_for_usage", side_effect=fast_wait), \
                self.assertLogs(level="WARNING") as logs:
            _, data = fetcher._usage_snapshot(SECOND)
        self.assertEqual(len(data["daily"]), 1)
        self.assertEqual(data["daily"][0]["date"], "2026-01-30")
        self.assertTrue(any("近30天" in line for line in logs.output))

    def test_usage_waits_for_late_daily_payload(self):
        self.page.evaluate("""([a,b]) => {
            document.body.__vue__ = a;
            const click = options[2].onclick;
            options[2].onclick = () => {
                click();
                a.consInfo = b.consInfo;
                setTimeout(() => a.powerData = b.powerData, 80);
                setTimeout(() => a.sevenEleList = b.sevenEleList, 400);
            };
        }""", [readings(FIRST, 10), readings(SECOND, 20)])
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = self.page
        with patch.dict(os.environ, DAILY_FETCH_DAYS="7"):
            _, data = fetcher._usage_snapshot(SECOND)
        self.assertEqual(data["yearly_usage"], 20)
        self.assertEqual(data["daily"][0]["total_usage"], 20)

    def test_equal_readings_on_distinct_accounts(self):
        self.page.evaluate("""([a,b]) => {
            document.body.__vue__ = a;
            const click = options[2].onclick;
            options[2].onclick = () => {
                click();
                document.body.__vue__ = b;
            };
        }""", [readings(FIRST, 0), readings(SECOND, 0)])
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = self.page
        components, usage = fetcher._usage_snapshot(SECOND)
        self.assertEqual(usage_owners(components), {SECOND})
        self.assertEqual(usage["yearly_usage"], 0)

    def test_switch_from_default_without_bills(self):
        self.page.evaluate("""([a,b]) => {
            a.powerData = {};
            a.sevenEleList[0].dayElePq = '-';
            document.body.__vue__ = a;
            const click = options[2].onclick;
            options[2].onclick = () => {
                click();
                document.body.__vue__ = b;
            };
        }""", [readings(FIRST, 0), readings(SECOND, 10)])
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = self.page
        with patch("data_fetcher.wait_for_usage",
                   side_effect=lambda *a, **kw: wait_for_usage(*a, **kw, timeout=100)):
            _, usage = fetcher._usage_snapshot(SECOND)
        self.assertEqual(usage["yearly_usage"], 10)

    def test_wait_for_30_day_control_and_result(self):
        self.page.evaluate("""data => {
            document.body.__vue__ = data;
            const tab = document.createElement('button');
            tab.id = 'tab-second';
            document.body.append(tab);
            tab.onclick = () => setTimeout(() => {
                const radio = document.createElement('label');
                radio.className = 'el-radio';
                radio.textContent = '近30天';
                radio.onclick = () => setTimeout(() => {
                    data.sevenEleList.push({day:'2025-12-03', dayElePq:3});
                }, 350);
                document.body.append(radio);
            }, 150);
        }""", readings(FIRST, 5))
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = self.page
        with patch.dict(os.environ, DAILY_FETCH_DAYS="30"):
            components, data = fetcher._usage_snapshot(FIRST)
        self.assertTrue(has_month_range(components))
        self.assertEqual(data["daily"][-1]["date"], "2025-12-03")

    def test_unchanged_week_does_not_pass_month_check(self):
        self.page.evaluate("data => document.body.__vue__ = data", readings(FIRST, 1))
        with self.assertRaises(RangeUnavailable):
            wait_for_usage(self.page, FIRST, require_full=True, timeout=0)


class FetchTest(unittest.TestCase):
    def test_missing_day_and_real_zero(self):
        rows = [{"day": "2026-12-20", "dayElePq": "-", "thisVPq": "-"},
                {"day": "2026-12-19", "dayElePq": "0", "thisVPq": "0"}]
        daily = normalize_usage([{"data": {"tableData": rows}}])["daily"]
        self.assertEqual([(r["date"], r["total_usage"]) for r in daily], [("2026-12-19", 0)])

    def test_block_does_not_retry(self):
        fetcher = Mock()
        fetcher.fetch.side_effect = FetchStopped("RK001")
        with patch.object(main, "RETRY_TIMES_LIMIT", 5, create=True):
            main.run_task(fetcher)
        fetcher.fetch.assert_called_once()

    def test_ignored_stale_cache_does_not_trigger_login(self):
        updater = SensorUpdator.__new__(SensorUpdator)
        updater.update_one_userid = Mock()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, IGNORE_USER_ID=SECOND):
            path = Path(tmp) / "cache.json"
            updater._get_cache_file = lambda: str(path)
            path.write_text(json.dumps({FIRST: {"timestamp": main.datetime.now().isoformat()},
                                        SECOND: {"timestamp": "2020-01-01"}}))
            self.assertTrue(updater.republish())
            updater.update_one_userid.assert_called_once_with(FIRST, notify=False)

    @patch("data_fetcher.account_state")
    def test_open_view_retries_unready_account_state(self, state):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = Mock()
        state.side_effect = [
            FetchStopped("页面营业厅户号未就绪"),
            {"current": FIRST, "ids": [FIRST]},
        ]
        result = fetcher._open_view(BALANCE_URL)
        self.assertEqual(result, {"current": FIRST, "ids": [FIRST]})
        self.assertEqual(fetcher._page.goto.call_count, 2)

    def test_wait_after_login_waits_for_redirect(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        page = Mock()
        type(page).url = PropertyMock(side_effect=[
            LOGIN_URL + "?redirect=x", "https://www.95598.cn/osgweb/my95598"])
        self.assertTrue(fetcher._wait_after_login(page, timeout=2))
        page.wait_for_timeout.assert_any_call(250)
        page.wait_for_timeout.assert_any_call(1000)

    def test_wait_after_login_times_out_on_login_path(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        page = Mock()
        type(page).url = PropertyMock(return_value=LOGIN_URL + "#section")
        ticks = iter([0, 0, 2])
        with patch("data_fetcher.time.time", side_effect=lambda: next(ticks, 100)), \
                self.assertLogs(level="WARNING"):
            self.assertFalse(fetcher._wait_after_login(page, timeout=1))

    def test_login_finish_checks_redirect_result(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        with patch.object(fetcher, "_wait_after_login", return_value=False):
            self.assertFalse(fetcher._finish_login(Mock(), "ok"))

    def test_login_outcome_path_ignores_query_and_returns_challenge(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._is_rk001_blocked = Mock(return_value=False)
        fetcher._get_visible_login_error = Mock(return_value="")
        page = Mock()
        page.url = LOGIN_URL + "?from=home"
        event = {"seq": 2, "code": "RK1003", "srvrtCode": "", "message": ""}
        with patch("data_fetcher.get_login_auth_events", return_value=[event]):
            state, _ = fetcher._wait_for_login_outcome(
                page, timeout=1, expect_challenge=False, event_start=1)
        self.assertEqual(state, "challenge")

    def test_login_exception_after_submit_stops_retry(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._setup_browser = Mock(return_value=(Mock(), Mock(), Mock()))
        fetcher._random_delay = Mock()
        fetcher._close_browser = Mock()
        fetcher._login_attempted = True
        fetcher._is_rk001_blocked = Mock(return_value=False)
        fetcher._login = Mock(side_effect=PltTimeout("click timed out"))
        with patch("data_fetcher.ErrorWatcher.instance", return_value=Mock()), \
                self.assertRaisesRegex(FetchStopped, "登录提交后"):
            fetcher.fetch()
        fetcher._close_browser.assert_called_once()

    def test_login_runtime_error_is_not_rewrapped(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._setup_browser = Mock(return_value=(Mock(), Mock(), Mock()))
        fetcher._random_delay = Mock()
        fetcher._close_browser = Mock()
        fetcher._login_attempted = True
        fetcher._login = Mock(side_effect=RuntimeError("LLM 配置错误"))
        with patch("data_fetcher.ErrorWatcher.instance", return_value=Mock()), \
                self.assertRaisesRegex(RuntimeError, "LLM"):
            fetcher.fetch()

    def test_close_browser_swallows_cleanup_errors(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._browser = Mock()
        fetcher._browser.close.side_effect = RuntimeError("closed")
        fetcher._pw = Mock()
        fetcher._pw.stop.side_effect = RuntimeError("stopped")
        fetcher._context = fetcher._page = Mock()
        with self.assertLogs(level="WARNING"):
            fetcher._close_browser()
        self.assertIsNone(fetcher._browser)
        self.assertIsNone(fetcher._page)
        self.assertIsNone(fetcher._pw)

    def test_dom_yearly_data_written_once_with_query_year(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._username = "user"
        fetcher.db = Mock()
        fetcher.db.connect_user_db.return_value = True
        fetcher._save_user_data(
            FIRST, 10.0, {}, "2025-01-31", 5.0,
            ["2025-01-31"], ["5.0"],
            ["1月1日-1月31日"], ["120"], ["60"],
            60.0, 120.0,
            tou_data={"year": "2025", "yearly_usage": None,
                      "yearly_charge": None, "daily": [], "months": []},
            bill_tou_data=None, user_name="", usage_year="2025",
        )
        fetcher.db.insert_yearly_data.assert_called_once()
        yearly = fetcher.db.insert_yearly_data.call_args.args[0]
        self.assertEqual(yearly["year"], "2025")
        self.assertEqual(yearly["total_usage"], 120.0)
        self.assertEqual(yearly["total_charge"], 60.0)
        monthly = fetcher.db.insert_monthly_data.call_args.args[0]
        self.assertEqual(monthly["month"], "2025-01")

    def test_balance_skips_empty_mixin_and_prefers_plain_id(self):
        result = normalize_balance([
            {"data": {"mixinGetYuEdata": {}}},
            {"data": {"mixinGetYuEdata": {
                "consNo": "masked", "consNo_dst": FIRST,
                "historyOwe": "12.5", "amtTime": "2026-01-01"}}},
        ])
        self.assertEqual(result["user_id"], FIRST)
        self.assertEqual(result["amount_due"], 12.5)

    def test_login_listener_removed_once_on_early_return(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher.DRIVER_IMPLICITY_WAIT_TIME = 1
        page = Mock()
        page.goto.side_effect = TimeoutError()
        with self.assertLogs(level="ERROR"):
            self.assertFalse(fetcher._login.__wrapped__(fetcher, page))
        page.remove_listener.assert_called_once_with("response", page.on.call_args.args[1])

    @patch("data_fetcher.SensorUpdator")
    @patch("data_fetcher.select_account")
    @patch("data_fetcher.account_state")
    def test_ignored_account_never_selected(self, state, select, updater):
        state.return_value = {"current": FIRST, "ids": [FIRST, SECOND]}
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = Mock()
        fetcher.IGNORE_USER_ID = {FIRST}
        fetcher.RETRY_WAIT_TIME_OFFSET_UNIT = 0
        fetcher._get_all_data = Mock(return_value=(None,) * 10)
        with self.assertLogs(level="ERROR"), self.assertRaises(FetchStopped):
            fetcher._fetch_accounts()
        select.assert_called_once_with(fetcher._page, SECOND)
        updater.return_value.update_one_userid.assert_not_called()

    @patch("data_fetcher.SensorUpdator")
    @patch("data_fetcher.select_account", side_effect=page_guard.LoginRequired("安全验证"))
    @patch("data_fetcher.account_state", return_value={"ids": [FIRST, SECOND]})
    def test_security_prompt_stops_remaining_accounts(self, state, select, updater):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = Mock()
        fetcher.IGNORE_USER_ID = set()
        with self.assertRaises(page_guard.LoginRequired):
            fetcher._fetch_accounts()
        select.assert_called_once_with(fetcher._page, FIRST)
        updater.return_value.update_one_userid.assert_not_called()

    def test_new_year_pairs_chart_with_actual_dates(self):
        rows = [{"day": "2025-12-31", "dayElePq": 5}, {"day": "2026-01-01", "dayElePq": 6}]
        chart = [{"day": "01/01", "dayElePq": 6, "thisVPq": 2},
                 {"day": "12/31", "dayElePq": 5, "thisVPq": 1}]
        for extra in ({"sevenEleList": rows}, {"end": "2026-01-02"}):
            result = normalize_usage([{"data": {"new_sevenEleList": chart, **extra}}])["daily"]
            self.assertEqual([(r["date"], r["valley_usage"]) for r in result],
                             [("2026-01-01", 2), ("2025-12-31", 1)])

    def test_month_timeout_preserves_valid_week_and_warns(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = Mock()
        week = [{"data": readings(FIRST, 5)}]
        with patch.dict(os.environ, DAILY_FETCH_DAYS="30"), \
                patch("data_fetcher.account_state", return_value={"current": FIRST}), \
                patch("data_fetcher.wait_for_usage",
                      side_effect=[(week, normalize_usage(week)), RangeUnavailable()]), \
                self.assertLogs(level="WARNING") as logs:
            components, data = fetcher._usage_snapshot(FIRST)
        self.assertIn("近30天", logs.output[0])
        self.assertEqual(components, week)
        self.assertEqual(data["daily"][0]["total_usage"], 5)

    def test_different_daily_lists_must_not_be_joined(self):
        current = [{"day": "2026-01-01", "dayElePq": 10}, {"day": "2026-01-02", "dayElePq": 12}]
        stale = [{"day": "2026-01-01", "dayElePq": 10, "thisVPq": 9},
                 {"day": "2026-01-02", "dayElePq": 11, "thisVPq": 2}]
        extra = [{"day": "2026-01-03", "dayElePq": 17}]
        result = normalize_usage([{"data": {"sevenEleList": current}},
                                  {"data": {"tableData": stale, "sevenEleList": extra}}])
        self.assertEqual([(r["date"], r["valley_usage"]) for r in result["daily"]],
                         [("2026-01-02", None), ("2026-01-01", None)])

    def test_masked_bill_is_not_a_conflicting_plain_id(self):
        data = readings(FIRST, 1)
        data["billList"] = [{"ym": "202601", "basicInfo": {"consNo": "123****5678"}}]
        self.assertEqual(usage_owners([{"data": data}]), {FIRST})
