from AlgorithmImports import *
from collections import deque
from datetime import date
import math
import numpy as np


class QualityMomentumResearch(QCAlgorithm):
    """点时财务质量、增长与十二减一月动量的月度横截面研究。"""

    def initialize(self):
        self.set_start_date(2016, 1, 4)
        self.set_end_date(2026, 10, 30)
        self.set_cash(100_000)
        self.settings.seed_initial_prices = True
        self._start = date(2016, 1, 4)
        self._capital = 100_000.0

        cost_bps = float(self.get_parameter("cost_bps") or "5")
        if not 0 <= cost_bps <= 100:
            raise ValueError("单边成本参数必须在 0 到 100 个基点之间")
        self._fee_model = BasisPointFeeModel(cost_bps)
        self.add_security_initializer(self._initialize_security)

        self._spy = self.add_equity("SPY", Resolution.DAILY).symbol
        self._qqq = self.add_equity("QQQ", Resolution.DAILY).symbol
        self.set_benchmark(self._spy)

        self.universe_settings.resolution = Resolution.DAILY
        self.universe_settings.data_normalization_mode = DataNormalizationMode.ADJUSTED
        self.universe_settings.asynchronous = False
        self.universe_settings.schedule.on(self.date_rules.month_start(self._spy))
        self.add_universe(self._select_universe)
        self.schedule.on(
            self.date_rules.month_start(self._spy),
            self.time_rules.after_market_close(self._spy, 1),
            self._rebalance,
        )

        self._last_selection_month = None
        self._selected = []
        self._previous_features = {}
        self._previous_prices = {}
        self._factor_ics = {name: deque(maxlen=36) for name in ("quality", "growth", "momentum")}
        self._baseline_values = {"SPY": self._capital, "QQQ": self._capital}
        self._baseline_prices = {"SPY": None, "QQQ": None}
        self._baseline_peaks = {"SPY": self._capital, "QQQ": self._capital}
        self._baseline_drawdowns = {"SPY": 0.0, "QQQ": 0.0}
        self._peak_equity = self._capital
        self._max_drawdown = 0.0
        self._max_daily_weight = 0.0
        self._max_gross_exposure = 0.0
        self._last_plot_month = None

    def _initialize_security(self, security):
        security.set_fee_model(self._fee_model)

    @staticmethod
    def _number(value):
        try:
            value = getattr(value, "value", getattr(value, "Value", value))
            value = float(value)
            return value if math.isfinite(value) else None
        except (TypeError, ValueError, AttributeError):
            return None

    @classmethod
    def _field(cls, fundamental, group, field):
        try:
            return cls._number(getattr(getattr(fundamental, group), field))
        except (AttributeError, TypeError):
            return None

    @staticmethod
    def _rank(values):
        valid = [(symbol, value) for symbol, value in values.items() if value is not None]
        valid.sort(key=lambda item: item[1])
        count = len(valid)
        if count == 0:
            return {}
        if count == 1:
            return {valid[0][0]: 0.5}
        return {symbol: index / (count - 1) for index, (symbol, _) in enumerate(valid)}

    @staticmethod
    def _spearman(left, right):
        if len(left) < 30:
            return None
        left_rank = np.argsort(np.argsort(np.asarray(left, dtype=float)))
        right_rank = np.argsort(np.argsort(np.asarray(right, dtype=float)))
        value = float(np.corrcoef(left_rank, right_rank)[0, 1])
        return value if math.isfinite(value) else None

    def _update_factor_ics(self):
        if not self._previous_features:
            return
        history = self.history(
            list(self._previous_features), 22, Resolution.DAILY,
            data_normalization_mode=DataNormalizationMode.ADJUSTED,
        )
        if history.empty or "close" not in history.columns:
            return
        closes = history["close"].unstack(0)
        if closes.empty:
            return
        factor_values = {name: [] for name in self._factor_ics}
        realized_returns = []
        for symbol, features in self._previous_features.items():
            old_price = self._previous_prices.get(symbol)
            if symbol not in closes.columns:
                continue
            prices = closes[symbol].dropna()
            new_price = float(prices.iloc[-1]) if not prices.empty else None
            if not old_price or old_price <= 0:
                continue
            if new_price is None or new_price <= 0:
                continue
            realized_returns.append(new_price / old_price - 1.0)
            for name in factor_values:
                factor_values[name].append(features[name])
        for name, values in factor_values.items():
            ic = self._spearman(values, realized_returns)
            if ic is not None:
                self._factor_ics[name].append(ic)

    def _factor_weights(self):
        names = tuple(self._factor_ics)
        if min(len(self._factor_ics[name]) for name in names) < 24:
            return {"quality": 0.4, "growth": 0.2, "momentum": 0.4}
        mean_ic = np.asarray([np.mean(self._factor_ics[name]) for name in names], dtype=float)
        positive = np.maximum(mean_ic, 0.0)
        if positive.sum() == 0:
            return {name: 1.0 / len(names) for name in names}
        dynamic = positive / positive.sum()
        equal = 1.0 / len(names)
        return {name: 0.5 * equal + 0.5 * float(weight) for name, weight in zip(names, dynamic)}

    def _select_universe(self, fundamentals):
        month = (self.time.year, self.time.month)
        if month == self._last_selection_month:
            return Universe.UNCHANGED
        self._last_selection_month = month

        self._update_factor_ics()

        eligible = []
        for f in fundamentals:
            if f.symbol in (self._spy, self._qqq):
                continue
            if not f.has_fundamental_data or f.price < 5 or f.dollar_volume < 5_000_000:
                continue
            roe = self._field(f, "operation_ratios", "roe")
            roa = self._field(f, "operation_ratios", "roa")
            operating_margin = self._field(f, "operation_ratios", "operation_margin")
            revenue_growth = self._field(f, "operation_ratios", "revenue_growth")
            net_income_growth = self._field(f, "operation_ratios", "net_income_growth")
            quality = [x for x in (roe, roa, operating_margin) if x is not None]
            growth = [x for x in (revenue_growth, net_income_growth) if x is not None]
            if len(quality) < 2 or not growth:
                continue
            eligible.append({
                "symbol": f.symbol,
                "price": float(f.price),
                "dollar_volume": float(f.dollar_volume),
                "roe": roe,
                "roa": roa,
                "operating_margin": operating_margin,
                "revenue_growth": revenue_growth,
                "net_income_growth": net_income_growth,
            })
        eligible.sort(key=lambda row: row["dollar_volume"], reverse=True)
        eligible = eligible[:300]
        symbols = [row["symbol"] for row in eligible]
        if not symbols:
            self._selected = []
            return []

        history = self.history(symbols, 253, Resolution.DAILY)
        if history.empty or "close" not in history.columns:
            self._selected = []
            return []
        closes = history["close"].unstack(0)
        momentum = {}
        selection_prices = {}
        for symbol in symbols:
            if symbol not in closes.columns:
                continue
            series = closes[symbol].dropna().to_numpy(dtype=float)
            if len(series) >= 253 and series[-253] > 0 and series[-22] > 0:
                momentum[symbol] = series[-22] / series[-253] - 1.0
                selection_prices[symbol] = float(series[-1])

        rows = {row["symbol"]: row for row in eligible if row["symbol"] in momentum}
        if not rows:
            self._selected = []
            return []

        component_names = ("roe", "roa", "operating_margin", "revenue_growth", "net_income_growth")
        component_ranks = {
            name: self._rank({symbol: row[name] for symbol, row in rows.items()})
            for name in component_names
        }
        component_ranks["momentum"] = self._rank(momentum)
        features = {}
        for symbol, row in rows.items():
            quality = [component_ranks[name][symbol] for name in ("roe", "roa", "operating_margin") if symbol in component_ranks[name]]
            growth = [component_ranks[name][symbol] for name in ("revenue_growth", "net_income_growth") if symbol in component_ranks[name]]
            if not quality or not growth or symbol not in component_ranks["momentum"]:
                continue
            features[symbol] = {
                "quality": float(np.mean(quality)),
                "growth": float(np.mean(growth)),
                "momentum": component_ranks["momentum"][symbol],
            }
        if not features:
            self._selected = []
            return []

        weights = self._factor_weights()
        ranked = sorted(
            features,
            key=lambda symbol: sum(weights[name] * features[symbol][name] for name in weights),
            reverse=True,
        )
        self._selected = ranked[:67]
        self._previous_features = features
        self._previous_prices = {symbol: selection_prices[symbol] for symbol in features}
        self.log(
            "月度选股：候选 {} 只，持仓 {} 只；质量 {:.3f}、增长 {:.3f}、动量 {:.3f}".format(
                len(features), len(self._selected), weights["quality"], weights["growth"], weights["momentum"]
            )
        )
        return self._selected

    def _rebalance(self):
        if not self._selected:
            self.log("月度调仓：本月没有有效选股，退出旧仓并持有现金")
            self.liquidate()
            return
        target_weight = min(0.0199, 0.99 / len(self._selected))
        targets = [PortfolioTarget(symbol, target_weight) for symbol in self._selected]
        self.log(
            "月度调仓：提交 {} 只股票的目标持仓，单股 {:.3%}，目标总仓位不超过 99%".format(
                len(targets), target_weight
            )
        )
        self.set_holdings(targets, liquidate_existing_holdings=True)

    def on_data(self, data):
        for label, symbol in (("SPY", self._spy), ("QQQ", self._qqq)):
            if symbol not in data.bars:
                continue
            price = float(data.bars[symbol].close)
            previous = self._baseline_prices[label]
            if previous and previous > 0:
                self._baseline_values[label] *= price / previous
            self._baseline_prices[label] = price
            self._baseline_peaks[label] = max(self._baseline_peaks[label], self._baseline_values[label])
            drawdown = self._baseline_values[label] / self._baseline_peaks[label] - 1.0
            self._baseline_drawdowns[label] = min(self._baseline_drawdowns[label], drawdown)
        month = (self.time.year, self.time.month)
        if month != self._last_plot_month:
            for label in ("SPY", "QQQ"):
                self.plot("基准比较", label, self._baseline_values[label])
            self.plot("基准比较", "策略", self.portfolio.total_portfolio_value)
            self._last_plot_month = month
        total_value = float(self.portfolio.total_portfolio_value)
        self._peak_equity = max(self._peak_equity, total_value)
        if self._peak_equity > 0:
            self._max_drawdown = min(self._max_drawdown, total_value / self._peak_equity - 1.0)
        if total_value > 0:
            gross_exposure = 0.0
            for holding in self.portfolio.values():
                if not holding.invested:
                    continue
                weight = float(holding.holdings_value) / total_value
                gross_exposure += abs(weight)
                self._max_daily_weight = max(self._max_daily_weight, abs(weight))
                if (
                    holding.symbol in data.bars
                    and weight > 0.0199
                    and not self.transactions.get_open_orders(holding.symbol)
                ):
                    self.set_holdings(holding.symbol, 0.0199)
            self._max_gross_exposure = max(self._max_gross_exposure, gross_exposure)

    def on_end_of_algorithm(self):
        years = max((self.time.date() - self._start).days / 365.25, 1.0 / 365.25)
        strategy = float(self.portfolio.total_portfolio_value) / self._capital
        summary = [
            "期末权益 ${:,.2f}".format(self.portfolio.total_portfolio_value),
            "策略总收益 {:.2%}".format(strategy - 1.0),
            "策略最大回撤 {:.2%}".format(self._max_drawdown),
            "持仓上限审计 {:.3%}".format(self._max_daily_weight),
            "最大总敞口 {:.2%}".format(self._max_gross_exposure),
        ]
        for name, value in (("策略", strategy), ("SPY", self._baseline_values["SPY"] / self._capital), ("QQQ", self._baseline_values["QQQ"] / self._capital)):
            cagr = value ** (1.0 / years) - 1.0 if value > 0 else -1.0
            if name == "策略":
                drawdown = self._max_drawdown
            else:
                drawdown = self._baseline_drawdowns[name]
            summary.append("{}复合年化 {:.2%}；最大回撤 {:.2%}".format(name, cagr, drawdown))
        self.log("最终摘要：" + "；".join(summary))


class BasisPointFeeModel(FeeModel):
    def __init__(self, bps):
        self._rate = float(bps) / 10_000.0

    def get_order_fee(self, parameters):
        order = parameters.order
        price = float(parameters.security.price)
        fee = abs(float(order.absolute_quantity) * price) * self._rate
        return OrderFee(CashAmount(fee, "USD"))
