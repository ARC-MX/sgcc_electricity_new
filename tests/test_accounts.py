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
from accounts import FetchStopped, account_state, select_account
from data_fetcher import DataFetcher
from sensor_updator import SensorUpdator
from vue_state import normalize_usage

FIRST = "1000000000001"
SECOND = "1000000000002"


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
