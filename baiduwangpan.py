#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""
cron: 1 4 * * *
new Env('百度网盘签到')
"""

import os
import time
import re
import json
import random
import requests
from datetime import datetime, timedelta, timezone

try:
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except ImportError:  # pragma: no cover
    HTTPAdapter = None
    Retry = None

# ---------------- 统一通知模块加载 ----------------
hadsend = False
send = None
try:
    from notify import send
    hadsend = True
    print("✅ 已加载notify.py通知模块")
except ImportError:
    print("⚠️  未加载通知模块，跳过通知功能")

# ---------------- 全局常量 ----------------
TZ = timezone(timedelta(hours=8))

# 配置项
BAIDU_COOKIE = os.environ.get('BAIDU_COOKIE', '')


def _get_int_env(name, default, min_value=None, max_value=None):
    """读取整数环境变量，支持取值范围保护"""
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == '':
        value = default
    else:
        try:
            value = int(str(raw).strip())
        except (ValueError, TypeError):
            print(f"⚠️ 环境变量 {name} 不是有效整数，使用默认值 {default}")
            value = default
    if min_value is not None and value < min_value:
        print(f"⚠️ 环境变量 {name} = {value} 小于下限 {min_value}，已按 {min_value} 处理")
        value = min_value
    if max_value is not None and value > max_value:
        print(f"⚠️ 环境变量 {name} = {value} 大于上限 {max_value}，已按 {max_value} 处理")
        value = max_value
    return value


def _get_bool_env(name, default=True):
    """读取布尔环境变量"""
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == '':
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on", "y")


# MAX_RANDOM_DELAY 限制在 0 ~ 1800 秒
max_random_delay = _get_int_env("MAX_RANDOM_DELAY", 600, 0, 1800)
random_signin = _get_bool_env("RANDOM_SIGNIN", True)
privacy_mode = _get_bool_env("PRIVACY_MODE", True)

HEADERS = {
    'Connection': 'keep-alive',
    'Accept': 'application/json, text/plain, */*',
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
        'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.0.0 '
        'Safari/537.36'
    ),
    'X-Requested-With': 'XMLHttpRequest',
    'Sec-Fetch-Site': 'same-origin',
    'Sec-Fetch-Mode': 'cors',
    'Sec-Fetch-Dest': 'empty',
    'Referer': 'https://pan.baidu.com/wap/svip/growth/task',
    'Accept-Language': 'zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7',
}

# 视为「今日已签到 / 已处理」的关键字
ALREADY_KEYWORDS = ("已签到", "重复签到", "重复", "not allow", "exceeded", "超出", "超限", "已回答", "已答")
# Cookie 失效的错误码
ERRNO_COOKIE_INVALID = -6


def format_time_remaining(seconds):
    """格式化时间显示"""
    if seconds <= 0:
        return "立即执行"
    hours, minutes = divmod(seconds, 3600)
    minutes, secs = divmod(minutes, 60)
    if hours > 0:
        return f"{hours}小时{minutes}分{secs}秒"
    elif minutes > 0:
        return f"{minutes}分{secs}秒"
    else:
        return f"{secs}秒"


def wait_with_countdown(delay_seconds, task_name):
    """带倒计时的随机延迟等待"""
    if delay_seconds <= 0:
        return
    print(f"{task_name} 需要等待 {format_time_remaining(delay_seconds)}")
    remaining = delay_seconds
    while remaining > 0:
        if remaining <= 10 or remaining % 10 == 0:
            print(f"{task_name} 倒计时: {format_time_remaining(remaining)}")
        sleep_time = 1 if remaining <= 10 else min(10, remaining)
        time.sleep(sleep_time)
        remaining -= sleep_time


def notify_user(title, content):
    """统一通知函数"""
    if hadsend:
        try:
            send(title, content)
            print(f"✅ 通知发送完成: {title}")
        except Exception as e:
            print(f"❌ 通知发送失败: {e}")
    else:
        print(f"📢 {title}\n📄 {content}")


def _as_int(value, default=None):
    """安全转 int"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _match_keyword(text, keywords=ALREADY_KEYWORDS):
    """关键字匹配（基于已解析字段值，不依赖原始文本编码）"""
    if not text:
        return False
    lowered = str(text).lower()
    return any(kw.lower() in lowered for kw in keywords)


def build_session():
    """构建带重试策略的 Session"""
    session = requests.Session()
    if HTTPAdapter is not None and Retry is not None:
        try:
            retry = Retry(
                total=3,
                connect=3,
                read=3,
                backoff_factor=1,
                status_forcelist=[500, 502, 503, 504],
                allowed_methods=frozenset(["GET", "POST"]),
                raise_on_status=False,
            )
            adapter = HTTPAdapter(max_retries=retry)
            session.mount("http://", adapter)
            session.mount("https://", adapter)
        except Exception as e:  # pragma: no cover
            print(f"⚠️ 重试策略初始化失败，降级为普通 Session: {e}")
    return session


def parse_cookies(raw):
    """解析多账号 Cookie，兼容换行与 & 分隔"""
    if not raw or not str(raw).strip():
        return []
    normalized = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    candidates = re.split(r'[\n&]+', normalized)
    cookies = []
    invalid_count = 0
    for item in candidates:
        item = (item or "").strip()
        if not item:
            continue
        if "BDUSS=" not in item:
            invalid_count += 1
            print(f"⚠️ 跳过无效 Cookie 片段（未包含 BDUSS=）: {item[:20]}...")
            continue
        cookies.append(item)
    if invalid_count:
        print(f"⚠️ 共跳过 {invalid_count} 条无效 Cookie 片段")
    return cookies


class BaiduPan:
    name = "百度网盘"

    def __init__(self, cookie: str, index: int = 1):
        self.cookie = cookie
        self.index = index
        self.session = build_session()

    # ---------------- 统一请求 ----------------
    def _request(self, url, params=None):
        """统一 GET 请求，返回 dict。任何异常都转成 errno=-1 的 dict。"""
        headers = dict(HEADERS, Cookie=self.cookie)
        try:
            resp = self.session.get(url, params=params, headers=headers, timeout=15)
            resp.raise_for_status()
        except requests.exceptions.Timeout:
            return {"errno": -1, "error_msg": "请求超时"}
        except requests.exceptions.ConnectionError as e:
            return {"errno": -1, "error_msg": f"网络连接错误: {e}"}
        except requests.exceptions.HTTPError as e:
            status = getattr(getattr(e, "response", None), "status_code", "未知")
            return {"errno": -1, "error_msg": f"HTTP 状态码异常: {status}"}
        except requests.exceptions.RequestException as e:
            return {"errno": -1, "error_msg": f"请求异常: {e}"}

        try:
            data = resp.json()
        except (ValueError, json.JSONDecodeError):
            snippet = (resp.text or "")[:120].replace("\n", " ")
            return {"errno": -1, "error_msg": f"非JSON响应: {snippet}"}

        if not isinstance(data, dict):
            return {"errno": -1, "error_msg": "响应结构异常（非JSON对象）"}
        return data

    @staticmethod
    def _get_msg(data):
        """从响应中提取可读错误信息"""
        for key in ("error_msg", "show_msg", "msg", "error_description"):
            value = data.get(key)
            if value:
                return str(value)
        return ""

    def signin(self):
        """执行每日签到（三态判定）"""
        if not self.cookie.strip():
            self.add_message("❌ 未检测到 BAIDU_COOKIE，请检查配置。")
            return False, "Cookie配置错误"

        print("📝 正在执行签到...")
        url = "https://pan.baidu.com/rest/2.0/membership/level"
        params = {"app_id": "250528", "web": "5", "method": "signin"}

        data = self._request(url, params=params)
        errno = _as_int(data.get("errno"))

        if errno is None:
            msg = self._get_msg(data) or "响应缺少 errno 字段"
            self.add_message(f"❌ 签到失败: 响应异常 - {msg}")
            return False, f"签到失败: 响应异常 - {msg}"

        if errno == 0:
            points = data.get("points")
            if points is None:
                self.add_message("✅ 签到成功（响应未返回积分数值）")
                return True, "签到成功"
            self.add_message(f"✅ 签到成功，获得积分: {points}")
            print(f"🎁 今日奖励: {points}积分")
            return True, f"签到成功，获得{points}积分"

        msg = self._get_msg(data)

        if errno == ERRNO_COOKIE_INVALID:
            detail = f"签到失败: Cookie 已失效(errno={errno})"
            if msg:
                detail = f"{detail} - {msg}"
            self.add_message(f"❌ {detail}")
            return False, detail

        if _match_keyword(msg):
            self.add_message("📅 今日已签到")
            return True, "今日已签到"

        detail = f"签到失败: errno={errno}"
        if msg:
            detail = f"{detail} - {msg}"
        self.add_message(f"❌ {detail}")
        return False, detail

    def get_daily_question(self):
        """获取日常问题，返回 (status, answer, ask_id, message)"""
        if not self.cookie.strip():
            return "failed", None, None, "Cookie配置错误"

        print("🤔 正在获取每日问题...")
        url = "https://pan.baidu.com/act/v2/membergrowv2/getdailyquestion"
        params = {"app_id": "250528", "web": "5"}

        data = self._request(url, params=params)
        errno = _as_int(data.get("errno"))

        if errno is None:
            msg = self._get_msg(data) or "响应缺少 errno 字段"
            self.add_message(f"⚠️ 获取日常问题失败: 响应异常 - {msg}")
            return "failed", None, None, f"获取题目失败: 响应异常 - {msg}"

        if errno != 0:
            msg = self._get_msg(data)
            if errno == ERRNO_COOKIE_INVALID:
                detail = f"Cookie 已失效(errno={errno})"
            elif _match_keyword(msg):
                detail = f"今日暂无题目({msg})"
                self.add_message(f"📅 {detail}")
                return "skipped", None, None, detail
            else:
                detail = f"errno={errno}" + (f" - {msg}" if msg else "")
            self.add_message(f"⚠️ 获取日常问题失败: {detail}")
            return "failed", None, None, f"获取题目失败: {detail}"

        answer = data.get("answer")
        ask_id = data.get("ask_id")
        question = data.get("question")

        if answer is None or ask_id is None:
            self.add_message("⚠️ 未获取到今日题目（跳过）")
            return "skipped", None, None, "未获取到今日题目（跳过）"

        if question:
            print(f"❓ 今日问题: {question}")
            print(f"💡 答案: {answer}")
        return "ok", str(answer), str(ask_id), "已获取今日题目"

    def answer_question(self, answer, ask_id):
        """回答每日问题"""
        if not self.cookie.strip():
            return False, "Cookie配置错误"

        print("📝 正在回答每日问题...")
        url = "https://pan.baidu.com/act/v2/membergrowv2/answerquestion"
        params = {
            "app_id": "250528",
            "web": "5",
            "ask_id": ask_id,
            "answer": answer,
        }

        data = self._request(url, params=params)
        errno = _as_int(data.get("errno"))

        if errno is None:
            msg = self._get_msg(data) or "响应缺少 errno 字段"
            self.add_message(f"❌ 答题失败: 响应异常 - {msg}")
            return False, f"答题失败: 响应异常 - {msg}"

        if errno == 0:
            score = data.get("score")
            if score is None:
                self.add_message("✅ 答题成功（响应未返回积分数值）")
                return True, "答题成功"
            self.add_message(f"✅ 答题成功，获得积分: {score}")
            print(f"🎁 答题奖励: {score}积分")
            return True, f"答题成功，获得{score}积分"

        msg = self._get_msg(data)

        if errno == ERRNO_COOKIE_INVALID:
            detail = f"答题失败: Cookie 已失效(errno={errno})"
            if msg:
                detail = f"{detail} - {msg}"
            self.add_message(f"❌ {detail}")
            return False, detail

        if _match_keyword(msg):
            self.add_message("📅 今日已答题或次数已用完")
            return True, "今日已答题"

        detail = f"答题失败: errno={errno}"
        if msg:
            detail = f"{detail} - {msg}"
        self.add_message(f"❌ {detail}")
        return False, detail

    def get_user_info(self):
        """获取用户信息，返回 (user, level, value, vip_status, error)"""
        if not self.cookie.strip():
            return "未知用户", "未知", "未知", "未知", "Cookie配置错误"

        print("👤 正在获取用户信息...")
        url = "https://pan.baidu.com/rest/2.0/membership/user"
        params = {"app_id": "250528", "web": "5", "method": "query"}

        data = self._request(url, params=params)
        errno = _as_int(data.get("errno"))

        if errno is None:
            msg = self._get_msg(data) or "响应缺少 errno 字段"
            self.add_message(f"⚠️ 获取用户信息失败: 响应异常 - {msg}")
            return "未知用户", "未知", "未知", "未知", f"响应异常 - {msg}"

        if errno != 0:
            msg = self._get_msg(data)
            if errno == ERRNO_COOKIE_INVALID:
                detail = f"Cookie 已失效(errno={errno})"
            else:
                detail = f"errno={errno}" + (f" - {msg}" if msg else "")
            self.add_message(f"⚠️ 获取用户信息失败: {detail}")
            return "未知用户", "未知", "未知", "未知", detail

        level = data.get("current_level", "未知")
        value = data.get("current_value", "未知")
        user = data.get("username") or "未知用户"

        # VIP 类型解析：仅保留有依据的 0/1/2
        vip_map = {0: "普通用户", 1: "普通会员", 2: "超级会员"}
        vip_code = _as_int(data.get("vip_type"))
        vip_status = vip_map.get(vip_code, "未知")

        # 隐私保护处理
        if privacy_mode and user != "未知用户":
            if len(user) > 2:
                user = f"{user[0]}***{user[-1]}"
            else:
                user = "***"

        level_msg = f"当前会员等级: Lv.{level}，成长值: {value}，会员类型: {vip_status}"
        self.add_message(level_msg)

        print(f"👤 用户: {user}")
        print(f"🏆 等级: Lv.{level}")
        print(f"📊 成长值: {value}")
        print(f"💎 会员: {vip_status}")

        return user, level, value, vip_status, ""

    def add_message(self, msg: str):
        """统一打印消息"""
        print(msg)

    def main(self):
        """主执行函数，返回 (最终消息, 是否成功)"""
        print(f"\n==== 百度网盘账号{self.index} 开始签到 ====")

        if not self.cookie.strip():
            error_msg = """Cookie配置错误

❌ 错误原因: 未找到BAIDU_COOKIE环境变量

🔧 解决方法:
1. 打开百度网盘网页版: https://pan.baidu.com/
2. 登录您的账号
3. 按F12打开开发者工具
4. 切换到Network标签页，刷新页面
5. 找到任意请求的Request Headers
6. 复制完整的Cookie值
7. 在青龙面板中添加环境变量BAIDU_COOKIE
"""

            print(f"❌ {error_msg}")
            return error_msg, False

        # 1. 执行签到
        signin_success, signin_msg = self.signin()

        # 2. 随机等待
        time.sleep(random.uniform(2, 5))

        # 3. 获取并回答每日问题
        answer_success = False
        answer_msg = ""
        question_status, answer, ask_id, question_msg = self.get_daily_question()
        if question_status == "ok" and answer and ask_id:
            answer_success, answer_msg = self.answer_question(answer, ask_id)
        else:
            answer_msg = question_msg

        # 4. 获取用户信息
        user, level, value, vip_status, user_error = self.get_user_info()

        # 5. 组合结果消息
        final_msg = f"""🌟 百度网盘签到结果

👤 账号: {user}
🏆 等级: Lv.{level} ({value}成长值)
💎 会员: {vip_status}

📝 签到: {signin_msg}"""

        if answer_msg:
            final_msg += f"\n🤔 答题: {answer_msg}"
        if user_error:
            final_msg += f"\n👤 用户信息: {user_error}"

        final_msg += f"\n⏰ 时间: {datetime.now(TZ).strftime('%m-%d %H:%M')}"

        # 签到或答题任一成功都算成功
        is_success = signin_success or answer_success
        print(f"{'✅ 任务完成' if is_success else '❌ 任务失败'}")
        return final_msg, is_success


def _print_cookie_help():
    """打印 Cookie 配置帮助"""
    error_msg = """❌ 未找到BAIDU_COOKIE环境变量

🔧 获取Cookie的方法:
1. 打开百度网盘网页版: https://pan.baidu.com/
2. 登录您的账号
3. 按F12打开开发者工具
4. 切换到Network标签页，刷新页面
5. 找到任意请求的Request Headers
6. 复制完整的Cookie值
7. 在青龙面板中添加环境变量BAIDU_COOKIE（多账号用换行或 & 分隔）
"""
    print(error_msg)
    return error_msg


def main():
    """主程序入口"""
    print(f"==== 百度网盘签到开始 - {datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S')} ====")

    # 显示配置状态
    print(f"🔒 隐私保护模式: {'已启用' if privacy_mode else '已禁用'}")
    print(f"🎲 随机签到: {'已启用' if random_signin else '已禁用'}，最大延迟: {max_random_delay}秒")

    # ---------- 先校验 Cookie，再决定是否延迟 ----------
    # 运行时优先读取环境变量，兼容云函数按次注入配置的场景
    raw_cookies = os.environ.get('BAIDU_COOKIE', '') or BAIDU_COOKIE
    if not raw_cookies or not str(raw_cookies).strip():
        error_msg = _print_cookie_help()
        notify_user("百度网盘签到失败", error_msg)
        return

    cookies = parse_cookies(raw_cookies)
    if not cookies:
        error_msg = "❌ BAIDU_COOKIE 已配置，但未解析出任何有效账号（需包含 BDUSS=）"
        print(error_msg)
        notify_user("百度网盘签到失败", error_msg)
        return

    print(f"📝 共发现 {len(cookies)} 个账号")

    # 随机延迟（整体延迟，仅在 Cookie 校验通过后执行）
    if random_signin and max_random_delay > 0:
        delay_seconds = random.randint(0, max_random_delay)
        if delay_seconds > 0:
            print(f"🎲 随机延迟: {format_time_remaining(delay_seconds)}")
            wait_with_countdown(delay_seconds, "百度网盘签到")

    total_count = len(cookies)
    success_count = 0
    results = []

    for index, cookie in enumerate(cookies):
        try:
            # 账号间随机等待
            if index > 0:
                delay = random.uniform(10, 20)
                print(f"⏱️  随机等待 {delay:.1f} 秒后处理下一个账号...")
                time.sleep(delay)

            # 执行签到
            baidu_pan = BaiduPan(cookie, index + 1)
            result_msg, is_success = baidu_pan.main()

            if is_success:
                success_count += 1

            results.append({
                'index': index + 1,
                'success': is_success,
                'message': result_msg
            })

        except Exception as e:
            error_msg = f"账号{index + 1}: 执行异常 - {str(e)}"
            print(f"❌ {error_msg}")
            results.append({
                'index': index + 1,
                'success': False,
                'message': error_msg
            })

    # 按 results 统计，避免序号断裂
    success_count = sum(1 for r in results if r['success'])
    total_count = len(results)

    # ---------- 统一发一条汇总通知 ----------
    summary_msg = f"""📊 百度网盘签到汇总

📈 总计: {total_count}个账号
✅ 成功: {success_count}个
❌ 失败: {total_count - success_count}个
📊 成功率: {(success_count / total_count * 100) if total_count else 0:.1f}%
⏰ 完成时间: {datetime.now(TZ).strftime('%m-%d %H:%M')}"""

    summary_msg += "\n\n📋 详细结果:"
    for result in results:
        status_icon = "✅" if result['success'] else "❌"
        summary_msg += f"\n{status_icon} 账号{result['index']}：{result['message']}"

    notify_user("百度网盘签到汇总", summary_msg)

    print(
        f"\n==== 百度网盘签到完成 - 成功{success_count}/{total_count} - "
        f"{datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S')} ===="
    )


def handler(event, context):
    """云函数入口"""
    main()


if __name__ == "__main__":
    main()
