"""
BingX XAU-USDT Spread Bot
"""
import asyncio, hashlib, hmac, logging, math, time, uuid, os, signal, random
from enum import Enum, auto
from typing import Optional
import aiohttp
import config

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("xau-bot")

BOT_NAME = os.path.basename(os.path.dirname(os.path.abspath(__file__)))

CLOSE_MIN_HOLD_SEC = 0.0      # без задержки перед заменой

class State(Enum):
    IDLE  = auto()
    CLOSE = auto()

class PostOnlyBanError(Exception):
    pass

def _sign(params: dict) -> str:
    payload = "&".join(f"{k}={v}" for k, v in params.items())
    return hmac.new(config.SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()

def _ts() -> int:
    return int(time.time() * 1000)

async def tg_send(text: str, reply_markup=None):
    try:
        url = f"https://api.telegram.org/bot{config.TG_TOKEN}/sendMessage"
        proxy = getattr(config, 'PROXY', None)
        payload = {"chat_id": config.TG_CHAT_ID, "text": text, "parse_mode": "HTML"}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        async with aiohttp.ClientSession() as s:
            await s.post(url, json=payload, proxy=proxy)
    except Exception as e:
        log.warning(f"TG ошибка: {e}")

async def tg_answer_callback(callback_id: str):
    try:
        url = f"https://api.telegram.org/bot{config.TG_TOKEN}/answerCallbackQuery"
        proxy = getattr(config, 'PROXY', None)
        async with aiohttp.ClientSession() as s:
            await s.post(url, json={"callback_query_id": callback_id, "text": "Останавливаю..."}, proxy=proxy)
    except Exception as e:
        log.warning(f"TG callback ошибка: {e}")

class BingXRest:
    def __init__(self, session):
        self.session = session
        self.base    = config.REST_BASE
        self.headers = {"X-BX-APIKEY": config.API_KEY}

    def _signed_params(self, params):
        params["timestamp"] = _ts()
        params["signature"] = _sign(params)
        return params

    async def get(self, path, params=None):
        p = self._signed_params(params or {})
        proxy = getattr(config, 'PROXY', None)
        async with self.session.get(f"{self.base}{path}", params=p, headers=self.headers, proxy=proxy) as r:
            return await r.json()

    async def post(self, path, params):
        p = self._signed_params(params)
        proxy = getattr(config, 'PROXY', None)
        async with self.session.post(f"{self.base}{path}", params=p, headers=self.headers, proxy=proxy) as r:
            return await r.json()

    async def delete(self, path, params):
        p = self._signed_params(params)
        proxy = getattr(config, 'PROXY', None)
        async with self.session.delete(f"{self.base}{path}", params=p, headers=self.headers, proxy=proxy) as r:
            return await r.json()

    async def set_leverage(self):
        for side in ("LONG", "SHORT"):
            r = await self.post("/openApi/swap/v2/trade/leverage",
                {"symbol": config.SYMBOL, "side": side, "leverage": config.LEVERAGE})
            log.info(f"Плечо {side}: {r.get('data', {}).get('leverage', '?')}x")

    async def get_balance(self):
        r = await self.get("/openApi/swap/v2/user/balance")
        bal = r.get("data", {}).get("balance", {})
        if isinstance(bal, dict):
            return float(bal.get("availableMargin", 0))
        if isinstance(bal, list):
            for a in bal:
                if a.get("asset") == "USDT":
                    return float(a.get("availableMargin", 0))
        return 0.0

    async def get_position(self):
        r = await self.get("/openApi/swap/v2/user/positions", {"symbol": config.SYMBOL})
        for pos in r.get("data", []):
            if float(pos.get("positionAmt", 0)) != 0:
                return pos
        return None

    async def get_open_orders(self):
        r = await self.get("/openApi/swap/v2/trade/openOrders", {"symbol": config.SYMBOL})
        return r.get("data", {}).get("orders", [])

    async def cancel_all(self):
        await self.delete("/openApi/swap/v2/trade/allOpenOrders", {"symbol": config.SYMBOL})
        log.info("Отменены все ордера")

    async def cancel_order(self, order_id):
        await self.delete("/openApi/swap/v2/trade/order", {"symbol": config.SYMBOL, "orderId": order_id})

    async def place_limit(self, side, pos_side, price, qty, post_only=True):
        params = {
            "symbol": config.SYMBOL, "side": side, "positionSide": pos_side,
            "type": "LIMIT", "price": round(price, config.PRICE_DECIMALS),
            "quantity": round(qty, config.QTY_DECIMALS),
            "timeInForce": "PostOnly" if post_only else "GTC",
            "clientOrderID": uuid.uuid4().hex[:16],
        }
        r = await self.post("/openApi/swap/v2/trade/order", params)
        if r.get("code") == 0:
            oid = r["data"]["order"]["orderId"]
            log.info(f"Ордер {side}/{pos_side} price={price} qty={qty} id={oid}")
            return str(oid)
        if r.get("code") == 109400:
            raise PostOnlyBanError(str(r))
        log.error(f"Ошибка ордера: {r}")
        return None


class SpreadBot:
    def __init__(self, rest):
        self.rest = rest
        self.state = State.IDLE
        self.mark_price = self.best_bid = self.best_ask = None
        self.long_open_id = self.short_open_id = self.close_id = None
        self.last_placed_mark = None
        self._open_price = None
        self._open_side  = None
        self._open_qty   = None
        self._close_placed_time  = 0.0
        self._close_placed_price = None
        self._placing = False
        self._last_pos_check     = 0.0   # время последней проверки позиции в CLOSE
        self._price_history      = []    # rolling window цен для проверки волатильности

    async def _ws_loop(self):
        while True:
            try:
                await self._poll_market_data()
                if self.mark_price:
                    now = time.time()
                    self._price_history.append((now, self.mark_price))
                    # держим только последние 2 секунды
                    self._price_history = [(t, p) for t, p in self._price_history if now - t <= 2.0]
            except Exception as e:
                log.warning(f"Ошибка polling: {e}")
            await asyncio.sleep(0.2)

    async def _poll_market_data(self):
        proxy = getattr(config, 'PROXY', None)
        r = await self.rest.session.get(f"{config.REST_BASE}/openApi/swap/v2/quote/ticker",
            params={"symbol": config.SYMBOL}, proxy=proxy)
        d = await r.json()
        if d.get("code") != 0:
            return
        data = d.get("data", {})
        if isinstance(data, list):
            data = next((x for x in data if x.get("symbol") == config.SYMBOL), {})
        if data.get("lastPrice"):
            self.mark_price = float(data["lastPrice"])
        if data.get("bidPrice"):
            self.best_bid = float(data["bidPrice"])
        if data.get("askPrice"):
            self.best_ask = float(data["askPrice"])

    async def _main_loop(self):
        await asyncio.sleep(2)
        while True:
            try:
                if self.state == State.IDLE:
                    await self._tick_idle()
                    await asyncio.sleep(0.3)
                else:
                    await self._tick_close()
                    await asyncio.sleep(0)
            except Exception as e:
                log.error(f"Ошибка в tick: {e}")

    async def _tick_idle(self):
        if self.mark_price is None:
            return
        pos = await self.rest.get_position()
        if pos:
            side = pos["positionSide"]
            qty  = abs(float(pos["positionAmt"]))
            ep   = float(pos.get("avgPrice", 0))
            log.info(f"Позиция: {side} qty={qty} @ {ep}")
            self._open_side  = side
            self._open_qty   = qty
            self._open_price = ep
            await tg_send(
                f"📈 <b>{BOT_NAME}</b> — позиция открыта\n"
                f"Сторона: {side}\n"
                f"Объём: {qty}\n"
                f"Цена входа: {ep}\n"
                f"Текущая цена: {self.mark_price}"
            )
            await self._switch_to_close(pos)
            return
        if self._should_replace() and not self._placing:
            await self._place_opening_orders()

    def _should_replace(self):
        if not self.long_open_id and not self.short_open_id:
            return True
        if self.last_placed_mark is None:
            return True
        return abs(self.mark_price - self.last_placed_mark) / self.last_placed_mark >= config.REPLACE_THRESHOLD_PCT

    async def _place_opening_orders(self):
        self._placing = True
        try:
            jitter = getattr(config, 'OPEN_JITTER_MS', 0) / 1000.0
            if jitter > 0:
                await asyncio.sleep(random.uniform(0, jitter))
            # 1. Сначала отменяем старые ордера — без проверок, сразу
            if self.long_open_id or self.short_open_id:
                await self.rest.cancel_all()
                self.long_open_id = self.short_open_id = None
            # 2. Ждём пока диапазон цен за последние 2 сек < confirm_pct
            confirm_pct  = getattr(config, 'CONFIRM_PCT',  0.0002)
            while True:
                await asyncio.sleep(0.2)
                if len(self._price_history) < 3:
                    continue
                prices = [p for _, p in self._price_history]
                spread = (max(prices) - min(prices)) / min(prices)
                if spread < confirm_pct:
                    break
                log.info(f"Волатильность {spread*100:.3f}% > {confirm_pct*100:.3f}%, ждём...")
            mark = self.mark_price
            balance    = await self.rest.get_balance()
            margin     = balance * config.MARGIN_FRACTION
            long_price = round(mark * (1 - config.OPEN_OFFSET_PCT), config.PRICE_DECIMALS)
            short_price= round(mark * (1 + config.OPEN_OFFSET_PCT), config.PRICE_DECIMALS)
            long_qty   = _floor(margin * config.LEVERAGE / long_price,  config.QTY_DECIMALS)
            short_qty  = _floor(margin * config.LEVERAGE / short_price, config.QTY_DECIMALS)
            log.info(f"Opening | mark={mark} bal={balance:.2f} long@{long_price} qty={long_qty} short@{short_price} qty={short_qty}")
            try:
                self.long_open_id  = await self.rest.place_limit("BUY",  "LONG",  long_price,  long_qty)
                self.short_open_id = await self.rest.place_limit("SELL", "SHORT", short_price, short_qty)
                self.last_placed_mark = mark
            except PostOnlyBanError:
                # Если успели выставить лонг — отменяем
                try:
                    await self.rest.cancel_all()
                except Exception:
                    pass
                self.long_open_id = self.short_open_id = None
                log.warning("BingX 109400 — слишком много отмен PostOnly, пауза 10 минут")
                await tg_send(f"⚠️ <b>{BOT_NAME}</b> — BingX заблокировал PostOnly\nПауза 10 минут, потом продолжу автоматически")
                await asyncio.sleep(600)
                log.info("Пауза 10 мин закончилась, продолжаем")
        finally:
            self._placing = False

    async def _switch_to_close(self, pos):
        self.state = State.CLOSE
        await self.rest.cancel_all()
        self.long_open_id = self.short_open_id = None
        self.last_placed_mark = None
        self._close_placed_time  = 0.0
        self._close_placed_price = None
        log.info("Режим CLOSE")

    async def _tick_close(self):
        if self.best_bid is None or self.best_ask is None:
            return

        now = time.time()
        pos_side  = self._open_side
        close_qty = self._open_qty
        close_side = "SELL" if pos_side == "LONG" else "BUY"

        # Проверяем позицию раз в секунду (не каждый тик)
        if now - self._last_pos_check >= 1.0:
            self._last_pos_check = now
            pos = await self.rest.get_position()
            if not pos:
                log.info("Позиция закрыта → IDLE")
                close_price = self.best_bid if self._open_side == "LONG" else self.best_ask
                if self._open_price and self._open_qty:
                    if self._open_side == "LONG":
                        pnl = (close_price - self._open_price) * self._open_qty
                    else:
                        pnl = (self._open_price - close_price) * self._open_qty
                    pnl_emoji = "✅" if pnl >= 0 else "❌"
                    await tg_send(
                        f"💰 <b>{BOT_NAME}</b> — позиция закрыта\n"
                        f"Сторона: {self._open_side}\n"
                        f"Вход: {self._open_price} → Выход: ~{close_price}\n"
                        f"PnL: {pnl_emoji} {pnl:+.2f} USDT"
                    )
                self.state = State.IDLE
                self.close_id = None
                self._close_placed_time  = 0.0
                self._close_placed_price = None
                self._last_pos_check     = 0.0
                self._open_price = self._open_side = self._open_qty = None
                return
        tick       = getattr(config, 'CLOSE_TICK', 1) * 0.01
        now        = time.time()

        # Нет ордера → ставим сразу на 1 тик лучше лучшего предложения
        if not self.close_id:
            target = round(
                self.best_ask - tick if pos_side == "LONG" else self.best_bid + tick,
                config.PRICE_DECIMALS
            )
            self.close_id = await self.rest.place_limit(close_side, pos_side, target, close_qty, post_only=False)
            self._close_placed_time  = time.time()  # свежий timestamp после API вызова
            self._close_placed_price = target
            return

        # Минимальная пауза чтобы ордер успел встать в стакан
        if time.time() - self._close_placed_time < CLOSE_MIN_HOLD_SEC:
            return

        # Проверяем перебили ли нас
        our_price = self._close_placed_price
        if pos_side == "LONG":
            undercut   = self.best_ask < our_price
            new_target = round(self.best_ask - tick, config.PRICE_DECIMALS)
        else:
            undercut   = self.best_bid > our_price
            new_target = round(self.best_bid + tick, config.PRICE_DECIMALS)

        if not undercut:
            return  # мы первые — держим

        log.info(f"Перебили {our_price} → {new_target}, переставляем...")
        try:
            await self.rest.cancel_order(self.close_id)
        except Exception as e:
            log.warning(f"cancel ошибка: {e}")
        self.close_id = None

        new_target = round(
            self.best_ask - tick if pos_side == "LONG" else self.best_bid + tick,
            config.PRICE_DECIMALS
        )
        self.close_id = await self.rest.place_limit(close_side, pos_side, new_target, close_qty, post_only=False)
        self._close_placed_time  = time.time()  # свежий timestamp
        self._close_placed_price = new_target

    async def _shutdown(self):
        log.info("Сигнал остановки — отменяем все ордера...")
        try:
            await self.rest.cancel_all()
            await tg_send(f"🛑 <b>{BOT_NAME}</b> остановлен\nВсе ордера отменены")
        except Exception as e:
            log.warning(f"Ошибка при остановке: {e}")
        os._exit(0)  # выход с кодом 0 — run.sh не будет перезапускать

    async def _tg_poll_loop(self):
        offset = 0
        proxy = getattr(config, 'PROXY', None)
        url_updates = f"https://api.telegram.org/bot{config.TG_TOKEN}/getUpdates"
        while True:
            try:
                async with aiohttp.ClientSession() as s:
                    r = await s.get(url_updates, params={"offset": offset, "timeout": 2}, proxy=proxy, timeout=aiohttp.ClientTimeout(total=5))
                    data = await r.json()
                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    # inline кнопка
                    cb = upd.get("callback_query")
                    if cb and cb.get("data") == f"stop_{BOT_NAME}":
                        await tg_answer_callback(cb["id"])
                        log.info("TG стоп-кнопка нажата")
                        await self._shutdown()
                        return
                    # /stop команда
                    msg = upd.get("message", {})
                    if msg.get("text", "").strip().lower() in ("/stop", f"/stop@{BOT_NAME}"):
                        log.info("TG /stop команда")
                        await self._shutdown()
                        return
            except asyncio.CancelledError:
                return
            except Exception as e:
                log.warning(f"TG poll ошибка: {e}")
            await asyncio.sleep(1)

    async def run(self):
        log.info(f"Бот запущен | {config.SYMBOL} | плечо {config.LEVERAGE}x")
        ua = getattr(config, 'USER_AGENT', 'python-aiohttp')
        async with aiohttp.ClientSession(headers={"User-Agent": ua}) as session:
            self.rest = BingXRest(session)
            loop = asyncio.get_event_loop()
            loop.add_signal_handler(signal.SIGTERM, lambda: asyncio.ensure_future(self._shutdown()))
            loop.add_signal_handler(signal.SIGINT,  lambda: asyncio.ensure_future(self._shutdown()))
            await self.rest.set_leverage()
            await self.rest.cancel_all()
            stop_btn = {"inline_keyboard": [[{"text": f"🛑 Стоп {BOT_NAME}", "callback_data": f"stop_{BOT_NAME}"}]]}
            await tg_send(f"🚀 <b>{BOT_NAME}</b> запущен\n{config.SYMBOL} | {config.LEVERAGE}x", reply_markup=stop_btn)
            await asyncio.gather(self._ws_loop(), self._main_loop(), self._tg_poll_loop())


def _floor(value, decimals):
    factor = 10 ** decimals
    return math.floor(value * factor) / factor

if __name__ == "__main__":
    asyncio.run(SpreadBot(None).run())
