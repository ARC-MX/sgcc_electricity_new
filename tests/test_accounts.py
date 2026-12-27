"""Offline Playwright fixtures. Run with PYTHONPATH=scripts python -m unittest discover -s tests."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

import main
import sgcc_session
from accounts import FetchStopped, RangeUnavailable, account_state, select_account, wait_for_usage
from data_fetcher import DataFetcher
from sensor_updator import SensorUpdator
from vue_state import capture_usage, has_month_range, normalize_usage, usage_owners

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

    def test_pending_verification_blocks_navigation_and_cached_account(self):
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
        with self.assertRaises(sgcc_session.VerificationRequired):
            account_state(self.page)
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher.qr_mode = True
        fetcher._page = self.page
        fetcher._browser = Mock()
        with patch.object(sgcc_session, "save_session") as save:
            fetcher._fetch_accounts = lambda: account_state(self.page)
            with self.assertRaises(sgcc_session.VerificationRequired):
                fetcher.fetch()
            save.assert_not_called()
            fetcher._browser.close.assert_not_called()

    def test_inside_navigation_waits_for_old_selector_to_unmount(self):
        self.page.route("https://www.95598.cn/**", lambda route: route.fulfill(
            content_type="text/html", body='<div id="app"><div class="houseNum">old</div></div>'))
        self.page.goto(sgcc_session.ELECTRIC_USAGE_URL)
        self.page.evaluate("""() => {
            document.querySelector('#app').__vue__ = {$router: {
                currentRoute: {},
                resolve: path => ({route: {matched:[{}]}, href:'/osgweb'+path}),
                push: path => {
                    history.pushState({}, '', '/osgweb'+path);
                    setTimeout(()=>document.querySelector('.houseNum').remove(), 100);
                }
            }};
        }""")
        sgcc_session.open_view(self.page, sgcc_session.BALANCE_URL)
        self.assertEqual(self.page.url, sgcc_session.BALANCE_URL)
        self.assertFalse(self.page.query_selector(".houseNum"))
        self.page.set_content("<div>安全验证</div>")
        with self.assertRaises(sgcc_session.VerificationRequired):
            sgcc_session.open_view(self.page, sgcc_session.ELECTRIC_USAGE_URL)
        self.assertEqual(self.page.url, sgcc_session.BALANCE_URL)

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
        fetcher = Mock(qr_mode=False)
        fetcher.fetch.side_effect = FetchStopped("RK001")
        with patch.object(main, "RETRY_TIMES_LIMIT", 5, create=True):
            main.run_task(fetcher)
        fetcher.fetch.assert_called_once()

    def test_reuse_open_qr_tab(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher.qr_mode = True
        fetcher._page = Mock()
        fetcher._page.is_closed.return_value = False
        fetcher._fetch_accounts = Mock()
        with patch.object(sgcc_session, "save_session") as save:
            fetcher.fetch()
            save.assert_called_once_with(fetcher._page)
            fetcher._fetch_accounts.assert_called_once()

    def test_save_only_official_origin(self):
        page = Mock(url=sgcc_session.LOGIN_URL.replace("login", "electricityCharge"))
        page.context.storage_state.return_value = {
            "origins": [{"origin": sgcc_session.ORIGIN}, {"origin": "https://example.org"}],
            "cookies": [{"domain": ".95598.cn"}, {"domain": "example.org"}],
        }
        page.evaluate.return_value = {"demo": "test"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(sgcc_session, "get_data_dir", return_value=tmp):
            sgcc_session.save_session(page)
            path = Path(tmp) / "sgcc_session" / "state.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            storage = json.loads(path.read_text())["storage"]
            self.assertEqual(storage["origins"], [{"origin": sgcc_session.ORIGIN}])
            self.assertEqual(storage["cookies"], [{"domain": ".95598.cn"}])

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

    def test_scan_request_consumed_once(self):
        fetcher = Mock(qr_mode=True)
        with tempfile.TemporaryDirectory() as tmp:
            request = Path(tmp) / "request"
            request.touch()
            main.check_scan_request(fetcher, request)
            main.check_scan_request(fetcher, request)
        fetcher.fetch.assert_called_once_with(scan=True)

    @patch("data_fetcher.SensorUpdator")
    @patch("data_fetcher.select_account", side_effect=sgcc_session.LoginRequired("安全验证"))
    @patch("data_fetcher.account_state", return_value={"ids": [FIRST, SECOND]})
    def test_security_prompt_stops_remaining_accounts(self, state, select, updater):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher._page = Mock()
        fetcher.IGNORE_USER_ID = set()
        with self.assertRaises(sgcc_session.LoginRequired):
            fetcher._fetch_accounts()
        select.assert_called_once_with(fetcher._page, FIRST)
        updater.return_value.update_one_userid.assert_not_called()

    def test_first_scan_survives_failed_account(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher.qr_mode = True
        page = Mock()
        page.is_closed.return_value = False
        fetcher._fetch_accounts = Mock(side_effect=[FetchStopped("部分抓取失败"), None])
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(sgcc_session, "get_data_dir", return_value=tmp), \
                patch("data_fetcher.sync_playwright") as pw, \
                patch.object(sgcc_session, "login", return_value=page) as login, \
                patch.object(sgcc_session, "save_session") as save:
            with self.assertRaises(FetchStopped):
                fetcher.fetch(scan=True)
            save.assert_called_once_with(page)
            fetcher._browser.close.assert_not_called()
            fetcher._context.close.assert_not_called()
            fetcher.fetch()
            login.assert_called_once()
            pw.assert_called_once()

    def test_persistent_profile_launch_and_stale_lock_cleanup(self):
        pw = Mock()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(sgcc_session, "get_data_dir", return_value=tmp), \
                patch.dict(os.environ, QR_HEADLESS="false"):
            profile = Path(tmp) / "sgcc_session" / "profile"
            profile.mkdir(parents=True)
            lock = profile / "SingletonLock"
            lock.symlink_to("old-host-999")
            sgcc_session.launch_context(pw)
            self.assertFalse(lock.exists() or lock.is_symlink())
            self.assertEqual(profile.stat().st_mode & 0o777, 0o700)
            kwargs = pw.chromium.launch_persistent_context.call_args.kwargs
            self.assertEqual(kwargs["user_data_dir"], str(profile))
            self.assertFalse(kwargs["headless"])
            self.assertEqual(kwargs["locale"], "zh-CN")
            self.assertEqual(kwargs["timezone_id"], "Asia/Shanghai")
            self.assertIn("--lang=zh-CN", kwargs["args"])

    def test_restore_session_seeds_cookies_and_storage(self):
        context = Mock()
        context.cookies.return_value = []
        page = Mock()
        context.pages = [page]
        saved = {
            "storage": {
                "cookies": [{"name": "acw_tc", "value": "1", "domain": "www.95598.cn", "path": "/"}],
                "origins": [{"origin": sgcc_session.ORIGIN,
                             "localStorage": [{"name": "token", "value": "ls-val"}]}],
            },
            "session": {"accessToken": "ss-val"},
        }
        with tempfile.TemporaryDirectory() as tmp, patch.object(sgcc_session, "get_data_dir", return_value=tmp):
            sdir = Path(tmp) / "sgcc_session"
            sdir.mkdir(mode=0o700)
            (sdir / "state.json").write_text(json.dumps(saved))
            returned = sgcc_session.restore_session(context)
            self.assertIs(returned, page)
            context.add_cookies.assert_called_once_with(saved["storage"]["cookies"])
            script = page.add_init_script.call_args.args[0]
            self.assertIn("ls-val", script)
            self.assertIn("ss-val", script)

    def test_refresh_without_login(self):
        fetcher = Mock(qr_mode=True)
        with tempfile.TemporaryDirectory() as tmp:
            request = Path(tmp) / "request"
            request.with_name("fetch").touch()
            main.check_scan_request(fetcher, request)
            main.check_scan_request(fetcher, request)
            fetcher.fetch.assert_called_once_with(scan=False)

    def test_expired_qr_session_is_closed(self):
        fetcher = DataFetcher.__new__(DataFetcher)
        fetcher.qr_mode = True
        fetcher._page = Mock()
        fetcher._page.is_closed.return_value = False
        browser = fetcher._browser = Mock()
        fetcher._fetch_accounts = Mock(side_effect=sgcc_session.LoginRequired("登录失效"))
        with self.assertRaises(sgcc_session.LoginRequired):
            fetcher.fetch()
        browser.close.assert_called_once()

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
