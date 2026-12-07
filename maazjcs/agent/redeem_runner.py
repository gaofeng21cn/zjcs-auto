"""Combine saved and official codes, and record only observed game results."""
import json
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from maa.custom_action import CustomAction
from collab_activity import ContextController, _capture
from draw_quota_journal import QuotaJournal
from draw_wish import hit, role_key
from redeem_feed import CHINA, check_announcements

STATE = Path(__file__).resolve().parents[1] / 'config' / 'redeem'
RESULT_NODES = {
    'success': (r'兑换成功|兑换.*(?:已)?发放至邮箱', '兑换成功'),
    'already_used': (r'^(?:(?:该)?(?:兑换码|礼包码)?(?:已兑换过|已使用过|已被使用|已兑换|已使用|重复兑换)|您已领取过该奖励[，,]?无法重复领取)[！!。]?$', '已兑换'),
    'expired': (r'^(?:该)?(?:兑换码|礼包码)?(?:已过期|已失效)[！!。]?$', '已过期'),
    'outside_window': (r'^不在兑换时间内(?:[，,]?请重新确认)?[！!。]?$', '不在兑换时间内'),
    'invalid': (r'^(?:该)?(?:兑换码|礼包码)(?:无效|不存在|错误|不正确)(?:[，,]请重新确认)?[！!。]?$|^无效$', '无效'),
}


def read_state(path):
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict):
        raise ValueError(f'{path.name} 记录格式不正确')
    return state


def save_state(path, state):
    staging = path.with_suffix('.new')
    with staging.open('w', encoding='utf-8') as stream:
        json.dump(state, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(staging, path)


def official_codes(today):
    path = STATE / 'official.json'
    state = read_state(path)
    codes = {code: item for code, item in state.get('codes', {}).items()
             if (today - timedelta(days=14)).isoformat() <= item['published'] <= today.isoformat()}
    if state.get('checked') == today.isoformat():
        return list(codes), state.get('complete', True)
    try:
        fresh, complete = check_announcements(today)
    except (OSError, ValueError) as exc:
        print(f'[兑换码] 官方公告检查失败：{exc}', flush=True)
        fresh, complete = {}, False
    for code, item in fresh.items():
        if code not in codes:
            print(f"[兑换码] 发现官方码：{code}，发布于 {item['published']}，{item['source']}", flush=True)
        if code not in codes or item['published'] >= codes[code]['published']:
            codes[code] = item
    save_state(path, {'checked': today.isoformat(), 'complete': complete, 'codes': codes})
    return list(codes), complete


def run_task(context, node, override=None):
    result = context.run_task(node, pipeline_override=override) if override else context.run_task(node)
    return bool(result and result.status.succeeded)


def verify_result(context, controller):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        frame = _capture(controller)
        detail = context.run_recognition('RedeemOutcomeText', frame)
        texts = []
        for row in getattr(detail, 'all_results', []) or []:
            y = row.box.y if hasattr(row.box, 'y') else row.box[1]
            if not 545 <= y <= 605:
                texts.append(re.sub(r'\s+', '', str(row.text)))
        for status, (pattern, _) in RESULT_NODES.items():
            if any(re.search(pattern, text) for text in texts):
                return status
        if hit(context, 'ReceivePrize', frame):
            return 'success'
        if hit(context, 'DrawOtherClientLogin', frame):
            break
        time.sleep(.18)
    return 'pending'


class RedeemCodes(CustomAction):
    def run(self, context, argv):
        try:
            param = json.loads(argv.custom_action_param or '{}')
            today = datetime.now(CHINA).date()
            with QuotaJournal(STATE / 'task.json').exclusive_run():
                return self.redeem(context, param, today)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            print(f'[兑换码] 停止：{exc}', flush=True)
            return False

    def redeem(self, context, param, today):
        manual = re.split(r'[\r\n,，;；]+', param.get('codes', ''))
        official, source_ok = official_codes(today) if param.get('auto_official') is True else ([], True)
        codes = dict.fromkeys(code.strip() for code in [*official, *manual] if code.strip())
        if not codes:
            print('[兑换码] 没有待兑换的码', flush=True)
            return source_ok

        controller = ContextController(context)
        if hit(context, 'DrawOtherClientLogin', _capture(controller)) or not run_task(context, 'NavigationRecovery'):
            raise ValueError('无法确认游戏主界面')
        path = STATE / (role_key(context, controller) + '.json')
        history = read_state(path)
        day = today.isoformat()
        verified = source_ok
        skipped = 0
        for code in codes:
            previous = history.get(code, {})
            if previous.get('status') in RESULT_NODES:
                skipped += 1
                continue
            if previous.get('attempted') == day:
                print(f'[兑换码] {code} 今日已提交，等待复核', flush=True)
                verified = False
                continue
            if not run_task(context, 'RedeemPrepare'):
                run_task(context, 'RedeemCleanup')
                print(f'[兑换码] 无法打开兑换窗口：{code}', flush=True)
                return False
            history[code] = {'status': 'pending', 'attempted': day}
            save_state(path, history)
            submitted = run_task(context, 'RedeemSubmit', {
                'RedeemInputCode': {'action': {'param': {'input_text': code}}},
            })
            status = verify_result(context, controller) if submitted else 'pending'
            history[code]['status'] = status
            save_state(path, history)
            label = RESULT_NODES[status][1] if status in RESULT_NODES else '结果未确认，留待下次检查'
            print(f'[兑换码] {code}：{label}', flush=True)
            if not run_task(context, 'RedeemCleanup'):
                return False
            if status == 'pending':
                verified = False
        if skipped:
            print(f'[兑换码] 跳过 {skipped} 个已有确认结果的码', flush=True)
        return verified
