"""Binance Futures API integration for real trading."""

import hashlib
import hmac
import json
import time
import urllib.parse
import requests
from typing import Optional


class BinanceFuturesError(Exception):
    """Binance API error."""
    pass


class BinanceFuturesClient:
    """Client for Binance USDⓈ-M Futures API.

    Docs: https://binance-docs.github.io/apidocs/futures/en/
    """

    def __init__(self, api_key: str, api_secret: str, testnet: bool = False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = "https://demo-fapi.binance.com" if testnet else "https://fapi.binance.com"

    def _request(self, method: str, endpoint: str, params: dict = None) -> dict:
        """Make a signed request to Binance Futures API.

        Builds query string, signs with HMAC-SHA256.
        GET/DELETE: params go in URL query string.
        POST: params go in request body (form-encoded), URL is just the endpoint.
        """
        if params is None:
            params = {}

        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = 60000

        query_string = "&".join(
            f"{k}={v}" for k, v in sorted(params.items())
        )
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        headers = {"X-MBX-APIKEY": self.api_key}

        try:
            if method == "POST":
                body = f"{query_string}&signature={signature}"
                resp = requests.post(
                    f"{self.base_url}{endpoint}",
                    data=body,
                    headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
                    timeout=15,
                )
            else:
                url = f"{self.base_url}{endpoint}?{query_string}&signature={signature}"
                if method == "GET":
                    resp = requests.get(url, headers=headers, timeout=15)
                else:
                    resp = requests.delete(url, headers=headers, timeout=15)

            data = resp.json()

            data = resp.json()

            if resp.status_code != 200:
                code = data.get("code", "?")
                msg = data.get("msg", "unknown error")
                raise BinanceFuturesError(f"API error (code={code}): {msg}")

            return data

        except requests.exceptions.RequestException as e:
            raise BinanceFuturesError(f"HTTP request failed: {e}")
        except json.JSONDecodeError as e:
            raise BinanceFuturesError(f"Invalid JSON response (status {resp.status_code}): {resp.text[:500]}")

    def get_balance(self) -> float:
        """Get available USDC balance in futures wallet.

        Returns:
            float available balance in USDC
        """
        data = self._request("GET", "/fapi/v2/account")
        for asset in data.get("assets", []):
            if asset.get("asset") == "USDC":
                return float(asset.get("availableBalance", 0))
        return 0.0

    def set_leverage(self, leverage: int) -> dict:
        """Set leverage for BTCUSDC.

        Args:
            leverage: 1 to 125
        """
        return self._request("POST", "/fapi/v1/leverage", {
            "symbol": "BTCUSDC",
            "leverage": leverage,
        })

    def set_margin_type(self, margin_type: str = "ISOLATED") -> dict:
        """Set margin type (ISOLATED or CROSSED) for BTCUSDC."""
        return self._request("POST", "/fapi/v1/marginType", {
            "symbol": "BTCUSDC",
            "marginType": margin_type,
        })

    def get_order_book(self, limit: int = 5) -> dict:
        """Get order book top bids and asks.

        Returns:
            dict with 'bids' and 'asks' lists of [price, qty]
        """
        resp = self._request("GET", "/fapi/v1/depth", {
            "symbol": "BTCUSDC",
            "limit": limit,
        })
        return resp

    def open_position_maker(self, side: str, quantity: float, price: float,
                             reduce_only: bool = False) -> dict:
        """Open a position with a post-only limit order (maker fee).

        Uses timeInForce=GTX (post-only) — order is cancelled if it would be a taker.

        Args:
            side: "BUY" for long, "SELL" for short
            quantity: amount in BTC
            price: limit price
            reduce_only: if True, order only executes if it reduces position

        Returns:
            order response with orderId and status
        """
        params = {
            "symbol": "BTCUSDC",
            "side": side,
            "type": "LIMIT",
            "timeInForce": "GTX",
            "quantity": quantity,
            "price": price,
            "newOrderRespType": "RESULT",
        }
        if reduce_only:
            params["reduceOnly"] = "true"
        resp = self._request("POST", "/fapi/v1/order", params)
        return resp.get("data", resp)

    def get_order_status(self, order_id: int) -> dict:
        """Get order status by order ID.

        Returns:
            dict with status, executedQty, cumQuote, avgPrice
        """
        resp = self._request("GET", "/fapi/v1/order", {
            "symbol": "BTCUSDC",
            "orderId": order_id,
        })
        return resp

    def cancel_order(self, order_id: int) -> dict:
        """Cancel an open order."""
        resp = self._request("DELETE", "/fapi/v1/order", {
            "symbol": "BTCUSDC",
            "orderId": order_id,
        })
        return resp

    def open_position(self, side: str, quantity: float, leverage: int = 1,
                      margin_type: str = "ISOLATED") -> dict:
        """Open a futures position by market order.

        Automatically sets leverage and margin type before opening.

        Args:
            side: "BUY" for long, "SELL" for short
            quantity: amount in BTC (e.g., 0.001)
            leverage: leverage multiplier
            margin_type: "ISOLATED" or "CROSSED"

        Returns:
            filled order data including avgPrice, executedQty, cumQuote
        """
        # Set leverage and margin type first
        try:
            self.set_leverage(leverage)
        except Exception as e:
            raise BinanceFuturesError(f"Failed to set leverage: {e}")
        try:
            self.set_margin_type(margin_type)
        except Exception as e:
            print(f"  [WARN] Failed to set margin type: {e}")

        resp = self._request("POST", "/fapi/v1/order", {
            "symbol": "BTCUSDC",
            "side": side,
            "type": "MARKET",
            "quantity": quantity,
            "newOrderRespType": "RESULT",
        })

        return resp.get("data", resp)

    def place_stop_loss(self, side: str, stop_price: float,
                        working_type: str = "MARK_PRICE") -> dict:
        """Place a stop-loss via Algo Order API (STOP_MARKET + closePosition).

        Args:
            side: "SELL" for long positions, "BUY" for short positions
            stop_price: trigger price
            working_type: "MARK_PRICE" or "CONTRACT_PRICE"

        Returns:
            order response
        """
        resp = self._request("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL",
            "symbol": "BTCUSDC",
            "side": side,
            "type": "STOP_MARKET",
            "triggerPrice": stop_price,
            "closePosition": "true",
            "workingType": working_type,
        })
        return resp

    def place_stop_limit(self, side: str, trigger_price: float, limit_price: float,
                          quantity: float, working_type: str = "MARK_PRICE") -> dict:
        """Place a stop-limit via Algo Order API (STOP + price).

        When triggered, places a LIMIT order at limit_price.
        The limit order can fill as maker if it sits on the book.

        Args:
            side: "SELL" for long positions, "BUY" for short positions
            trigger_price: stop trigger price
            limit_price: limit price for the triggered order
            quantity: position quantity in BTC
            working_type: "MARK_PRICE" or "CONTRACT_PRICE"
        """
        resp = self._request("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL",
            "symbol": "BTCUSDC",
            "side": side,
            "type": "STOP",
            "triggerPrice": trigger_price,
            "price": limit_price,
            "quantity": quantity,
            "workingType": working_type,
        })
        return resp

    def place_take_profit_limit(self, side: str, trigger_price: float, limit_price: float,
                                quantity: float, working_type: str = "MARK_PRICE") -> dict:
        """Place a take-profit-limit via Algo Order API (TAKE_PROFIT + price).

        When triggered, places a LIMIT order at limit_price.
        The limit order can fill as maker if it sits on the book.

        Args:
            side: "SELL" for long positions, "BUY" for short positions
            trigger_price: take-profit trigger price
            limit_price: limit price for the triggered order
            quantity: position quantity in BTC
            working_type: "MARK_PRICE" or "CONTRACT_PRICE"
        """
        resp = self._request("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL",
            "symbol": "BTCUSDC",
            "side": side,
            "type": "TAKE_PROFIT",
            "triggerPrice": trigger_price,
            "price": limit_price,
            "quantity": quantity,
            "workingType": working_type,
        })
        return resp

    def place_take_profit(self, side: str, stop_price: float,
                          working_type: str = "MARK_PRICE",
                          quantity: Optional[float] = None) -> dict:
        """Place a take-profit via Algo Order API (TAKE_PROFIT_MARKET).

        Uses explicit quantity to avoid -4130 conflict with stop-loss
        (only one closePosition=true order allowed per direction).

        Args:
            side: "SELL" for long positions, "BUY" for short positions
            stop_price: trigger price
            working_type: "MARK_PRICE" or "CONTRACT_PRICE"
            quantity: position quantity in BTC. If provided, uses quantity
                      instead of closePosition=true to avoid conflict with SL.

        Returns:
            order response
        """
        params = {
            "algoType": "CONDITIONAL",
            "symbol": "BTCUSDC",
            "side": side,
            "type": "TAKE_PROFIT_MARKET",
            "triggerPrice": stop_price,
            "workingType": working_type,
        }
        if quantity is not None:
            params["quantity"] = quantity
        else:
            params["closePosition"] = "true"
        resp = self._request("POST", "/fapi/v1/algoOrder", params)
        return resp

    def get_open_algo_orders(self) -> list:
        """List open algo orders (SL/TP placed via Algo Order API)."""
        data = self._request("GET", "/fapi/v1/openAlgoOrders", {"symbol": "BTCUSDC"})
        return data if isinstance(data, list) else []

    def get_open_orders(self) -> list:
        """List open regular orders (limit orders placed by triggered STOP/TAKE_PROFIT)."""
        data = self._request("GET", "/fapi/v1/openOrders", {"symbol": "BTCUSDC"})
        return data if isinstance(data, list) else []

    def cancel_algo_order(self, algo_id: int) -> dict:
        """Cancel an open algo order by algoId.

        Args:
            algo_id: algoId from the order response
        """
        return self._request("DELETE", "/fapi/v1/algoOrder", {
            "symbol": "BTCUSDC",
            "algoId": algo_id,
        })

    def get_user_trades(self, symbol: str = "BTCUSDC", start_time: Optional[int] = None,
                        limit: int = 100) -> list:
        """Get trade fill history with realized PnL.

        Closing trades have non-zero realizedPnl — use this to get actual
        PnL from the exchange instead of calculating locally.

        Args:
            symbol: trading pair
            start_time: milliseconds timestamp, only trades after this time
            limit: max records (max 1000)

        Returns:
            list of trade fills with price, qty, realizedPnl, commission, side
        """
        params = {"symbol": symbol, "limit": min(limit, 1000)}
        if start_time is not None:
            params["startTime"] = start_time
        data = self._request("GET", "/fapi/v1/userTrades", params)
        return data if isinstance(data, list) else []

    def close_position_by_market(self, side: str) -> dict:
        """Close open position by market order.

        Gets current position size first, then places a MARKET order
        with the exact quantity (closePosition=true is not valid for MARKET).

        Args:
            side: "SELL" to close long, "BUY" to close short

        Returns:
            filled order data
        """
        pos = self.get_position()
        if pos is None:
            return {"status": "NO_POSITION"}
        qty = abs(float(pos.get("positionAmt", 0)))
        resp = self._request("POST", "/fapi/v1/order", {
            "symbol": "BTCUSDC",
            "side": side,
            "type": "MARKET",
            "quantity": qty,
            "newOrderRespType": "RESULT",
        })
        return resp.get("data", resp)

    def get_position(self) -> Optional[dict]:
        """Get current BTCUSDC position info.

        Returns:
            dict with positionAmt, entryPrice, markPrice, unrealizedProfit
            or None if no position
        """
        data = self._request("GET", "/fapi/v2/positionRisk", {"symbol": "BTCUSDC"})
        positions = data if isinstance(data, list) else data.get("data", [])
        for pos in positions:
            amt = float(pos.get("positionAmt", 0))
            if amt != 0:
                return pos
        return None

    def cancel_all_orders(self) -> dict:
        """Cancel all open orders for BTCUSDC."""
        return self._request("DELETE", "/fapi/v1/allOpenOrders", {
            "symbol": "BTCUSDC",
        })

    def get_exchange_info(self) -> dict:
        """Get exchange trading rules and symbol information."""
        data = self._request("GET", "/fapi/v1/exchangeInfo")
        return data

    def get_lot_size(self) -> dict:
        """Get LOT_SIZE filter for BTCUSDC.

        Returns:
            dict with minQty, maxQty, stepSize
        """
        info = self.get_exchange_info()
        for sym in info.get("symbols", []):
            if sym.get("symbol") == "BTCUSDC":
                for f in sym.get("filters", []):
                    if f.get("filterType") == "LOT_SIZE":
                        return {
                            "minQty": float(f["minQty"]),
                            "maxQty": float(f["maxQty"]),
                            "stepSize": float(f["stepSize"]),
                        }
        return {"minQty": 0.001, "maxQty": 1000, "stepSize": 0.001}

    def get_mark_price(self) -> float:
        """Get current mark price for BTCUSDC."""
        data = self._request("GET", "/fapi/v1/premiumIndex", {"symbol": "BTCUSDC"})
        return float(data.get("markPrice", 0))
