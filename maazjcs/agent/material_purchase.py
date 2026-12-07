"""Fill each material's game-reported daily purchase quota without overbuying."""
import json
import re
import time

from maa.custom_action import CustomAction
from collab_activity import ContextController, _capture
from decimal import Decimal


MATERIAL_TITLES = {
    '铁矿锤', '金矿镐', '陈旧拳套', '砂矿铲',
}


def token(context, frame, node, pattern):
    result = context.run_recognition(node, frame)
    values = {re.fullmatch(pattern, re.sub(r'\s+', '', row.text)).group()
              for row in getattr(result, 'all_results', []) or []
              if re.fullmatch(pattern, re.sub(r'\s+', '', row.text))}
    if len(values) != 1:
        raise ValueError(f'{node} 未能唯一识别')
    return values.pop()


def read_offer(context, frame, title):
    visible = token(context, frame, 'MaterialPurchaseDialog', r'购买(?:铁矿锤|金矿镐|陈旧拳套|砂矿铲)')
    if visible != f'购买{title}':
        raise ValueError('购买窗口的工具与当前素材不符')
    limit = token(context, frame, 'MaterialOrderLimit', r'今日限购[:：][0-9]{1,2}[/／][0-9]{1,2}')
    used, cap = map(int, re.findall(r'[0-9]+', limit))
    amount = int(token(context, frame, 'MaterialOrderAmount', r'[0-9]{1,2}'))
    if not 0 <= used <= cap or not 1 <= cap <= 20 or not 0 <= amount <= 20 or (not amount and used != cap):
        raise ValueError('购买数量或今日限购不合理')
    return used, cap, amount


def read_price(context, frame):
    value = token(context, frame, 'MaterialOrderCost', r'[1-9][0-9]{1,4}')
    return int(value)


def diamond_lower_bound(value):
    if value.isdigit():
        return int(value)
    compact = Decimal(value.removesuffix('万'))
    # Allow for the game's compact display rounding up by one last-place unit.
    step = Decimal(10) ** compact.as_tuple().exponent
    return max(0, int((compact - step) * 10000))


def click(controller, x, y):
    if not controller.post_click(x, y).wait().succeeded:
        raise ValueError('点击失败')


def match(context, node, frame):
    result = context.run_recognition(node, frame)
    return result if result and result.hit else None


def cancel(context, controller):
    frame = _capture(controller)
    if not match(context, 'MaterialPurchaseDialog', frame):
        return True
    button = match(context, 'CancelMaterialPurchase', frame)
    if not button:
        return False
    box = button.box
    click(controller, box.x + box.w // 2, box.y + box.h // 2)
    time.sleep(.55)
    return not match(context, 'MaterialPurchaseDialog', _capture(controller))


def prepare_order(context, controller, title, target):
    """Adjust and verify the quote. This function never clicks Purchase."""
    frame = _capture(controller)
    used, cap, amount = read_offer(context, frame, title)
    quantity = max(0, min(target, cap) - used)
    if not quantity:
        return used, cap, 0, 0
    price = read_price(context, frame)
    while amount != quantity:
        increase = amount < quantity
        click(controller, 536 if increase else 183, 699)
        time.sleep(.28)
        frame = _capture(controller)
        expected = amount + (1 if increase else -1)
        if read_offer(context, frame, title) != (used, cap, expected):
            raise ValueError('调整后数量或限购读数与预期不符')
        next_price = read_price(context, frame)
        if (next_price - price) * (1 if increase else -1) <= 0:
            raise ValueError('调整数量后总价没有按预期变化')
        amount, price = expected, next_price
    frame = _capture(controller)
    if read_offer(context, frame, title) != (used, cap, quantity) or read_price(context, frame) != price:
        raise ValueError('最终数量或报价发生变化')
    balance = diamond_lower_bound(token(context, frame, 'MaterialDiamondBalance',
                                        r'(?:[0-9]{1,7}|[0-9]{1,4}(?:\.[0-9]{1,2})?万)'))
    if balance < price:
        raise ValueError(f'钻石不足，需要 {price}，当前 {balance}')
    return used, cap, quantity, price


class MaterialPurchase(CustomAction):
    def run(self, context, argv):
        controller = ContextController(context)
        try:
            settings = json.loads(argv.custom_action_param or '{}')
            title, target = settings['title'], settings['target']
            if title not in MATERIAL_TITLES or type(target) is not int or not 1 <= target <= 20:
                return False
            click(controller, 692, 50)
            time.sleep(.75)
            used, cap, quantity, price = prepare_order(context, controller, title, target)
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            print(f'[素材购买] 未购买：{error}', flush=True)
            return cancel(context, controller)
        if not quantity:
            print(f'[素材购买] {title}今日已购 {used}/{cap}，已达设置目标 {target}', flush=True)
            return cancel(context, controller)
        try:
            buy = match(context, 'MaterialOrderBuy', _capture(controller))
            if not buy:
                raise ValueError('未确认购买按钮')
            box = buy.box
            print(f'[素材购买] {title}今日已购 {used}/{cap}，本次 {quantity} 次，共 {price} 钻', flush=True)
            click(controller, box.x + box.w // 2, box.y + box.h // 2)
            time.sleep(1)
            frame = _capture(controller)
            reward = match(context, 'ReceivePrize', frame)
            if reward:
                box = reward.box
                click(controller, box.x + box.w // 2, box.y + box.h // 2)
                time.sleep(.65)
                frame = _capture(controller)
            if not match(context, 'MaterialPurchaseDialog', frame):
                if not match(context, 'MaterialQuickLabel', frame):
                    raise ValueError('未确认返回素材页')
                click(controller, 692, 50)
                time.sleep(.75)
                frame = _capture(controller)
            observed, observed_cap, _ = read_offer(context, frame, title)
            if observed != used + quantity or observed_cap != cap:
                raise ValueError(f'购买后计数未确认：{observed}/{observed_cap}')
            print(f'[素材购买] {title}已核对今日次数 {used} → {observed}/{cap}', flush=True)
            return cancel(context, controller)
        except (ValueError, RuntimeError) as error:
            print(f'[素材购买] 成交待复核：{error}', flush=True)
            cancel(context, controller)
            return False
