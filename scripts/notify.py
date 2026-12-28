import typing as typ
import os
import logging
import math
import re
import requests

class PushplusNotify(typ.NamedTuple):

    def __call__(self, user_id, balance):
        BALANCE = float(os.getenv("BALANCE", 10.0))
        logging.info(f"检查电费余额。当余额低于 {BALANCE} 元时，将发送通知")
        if balance < BALANCE :
            PUSHPLUS_TOKEN = os.getenv("PUSHPLUS_TOKEN").split(",")
            for token in PUSHPLUS_TOKEN:
                title = "电费余额不足提醒"
                content = (f"您用户号{user_id}的当前电费余额为：{balance}元，请及时充值。" )
                url = ("http://www.pushplus.plus/send?token="+ token+ "&title="+ title+ "&content="+ content)
                resp = requests.get(url)
                logging.info(
                    f"用户 {user_id} 当前余额 {balance} 元低于 {BALANCE} 元，已发送通知，请注意查收并及时充值。"
                )
                return resp.status_code == 200
        return False

class UrlPushNotify(typ.NamedTuple):

    def __call__(self, user_id, balance):
        BALANCE = float(os.getenv("BALANCE", 10.0))
        logging.info(f"检查电费余额。当余额低于 {BALANCE} 元时，将发送通知")
        if balance < BALANCE :
            url = os.getenv("PUSH_URL")
            full_url = f"{url}"
            resp = requests.post(full_url, json={"user_id": user_id, "balance": balance})
            logging.info(
                f"用户 {user_id} 当前余额 {balance} 元低于 {BALANCE} 元，已发送通知，请注意查收并及时充值。"
            )
            return resp.status_code == 200
        return False


class WxPusherNotify(typ.NamedTuple):
    """向单个个人推送令牌发送低余额提醒，不包含户号。"""

    def __call__(self, user_id, balance):
        try:
            threshold = float(os.getenv("BALANCE", "10"))
            if not math.isfinite(threshold):
                raise ValueError
        except ValueError:
            logging.warning("BALANCE 不是有效金额，跳过 WxPusher 提醒")
            return False
        if type(balance) not in (int, float) or not math.isfinite(balance) or balance >= threshold:
            return False

        token = os.getenv("WXPUSHER_SPT", "").strip()
        if not re.fullmatch(r"SPT_[A-Za-z0-9_-]+", token):
            logging.warning("请配置一个有效的 WXPUSHER_SPT 个人推送令牌")
            return False

        content = "电费余额低于提醒阈值，请在 Home Assistant 中查看。"
        if os.getenv("WXPUSHER_INCLUDE_BALANCE", "").strip().lower() == "true":
            content = f"电费余额低于提醒阈值，当前余额为 {balance:.2f} 元。"
        try:
            response = requests.post(
                "https://wxpusher.zjiecode.com/api/send/message/simple-push",
                json={"spt": token, "content": content, "contentType": 1},
                timeout=(3, 5),
                allow_redirects=False,
            )
            if response.status_code != 200:
                logging.warning("WxPusher 请求失败，HTTP %s", response.status_code)
                return False
            result = response.json()
        except (requests.RequestException, ValueError, RecursionError):
            logging.warning("WxPusher 请求失败或响应解析失败")
            return False

        # 接口受理请求后，单个收件人仍可能失败。
        if not self._accepted(result):
            logging.warning("WxPusher 未受理请求")
            return False
        recipients = result.get("data")
        if not isinstance(recipients, list) or len(recipients) != 1 or not self._accepted(recipients[0]):
            logging.warning("WxPusher 未确认收件人受理结果")
            return False
        logging.info("WxPusher 已受理电费余额提醒")
        return True

    @staticmethod
    def _accepted(result):
        return isinstance(result, dict) and result.get("code") == 1000 and result.get("success", True) is True
