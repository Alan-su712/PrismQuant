from AlgorithmImports import *
from datetime import date
import math


class SchwabEquityFeeModel(FeeModel):
    """嘉信历史线上美股佣金与卖出监管费的参考估算。"""

    def get_order_fee(self, parameters):
        order = parameters.order
        security = parameters.security
        executed_on = security.local_time.date()

        if executed_on < date(2017, 2, 3):
            commission = 8.95
        elif executed_on < date(2017, 3, 3):
            commission = 6.95
        elif executed_on < date(2019, 10, 7):
            commission = 4.95
        else:
            commission = 0.0

        fee = commission
        if order.direction == OrderDirection.SELL:
            notional = abs(float(order.absolute_quantity) * float(security.price))
            section_31_rate = self._section_31_rate(executed_on)
            fee += notional * section_31_rate / 1_000_000.0
            fee += self._finra_taf(executed_on, float(order.absolute_quantity))

        return OrderFee(CashAmount(fee, "USD"))

    @staticmethod
    def _section_31_rate(executed_on):
        schedule = (
            (date(2016, 1, 1), 21.80),
            (date(2017, 7, 4), 23.10),
            (date(2018, 5, 22), 13.00),
            (date(2019, 4, 16), 20.70),
            (date(2020, 2, 18), 22.10),
            (date(2021, 2, 25), 5.10),
            (date(2022, 5, 14), 22.90),
            (date(2023, 2, 27), 8.00),
            (date(2024, 5, 22), 27.80),
            (date(2025, 5, 14), 0.00),
            (date(2026, 4, 4), 20.60),
        )
        for effective_date, rate in reversed(schedule):
            if executed_on >= effective_date:
                return rate
        return schedule[0][1]

    @staticmethod
    def _finra_taf(executed_on, shares):
        if shares <= 0 or date(2026, 10, 1) <= executed_on < date(2027, 1, 1):
            return 0.0
        if executed_on < date(2022, 1, 1):
            rate, cap = 0.000119, 5.95
        elif executed_on < date(2023, 1, 1):
            rate, cap = 0.000130, 6.49
        elif executed_on < date(2024, 1, 1):
            rate, cap = 0.000145, 7.27
        elif executed_on < date(2026, 1, 1):
            rate, cap = 0.000166, 8.30
        else:
            rate, cap = 0.000195, 9.79
        return min(shares * rate, cap)


class BasisPointSlippageModel:
    """按成交股价百分比模拟单边滑点。"""

    def __init__(self, basis_points):
        self.rate = float(basis_points) / 10_000.0

    def get_slippage_approximation(self, asset, order):
        return float(asset.price) * self.rate


class FundamentalMomentumAlgorithm(QCAlgorithm):
    """点时财报应计质量与12减1月动量的半年横截面策略。"""

    UNIVERSE_SIZE = 800
    MAX_POSITIONS = 67
    TARGET_EXPOSURE = 0.98
    REBALANCE_MONTHS = (1, 7)
    MIN_PRICE = 5.0
    MIN_DOLLAR_VOLUME = 5_000_000.0

    def initialize(self):
        self.set_start_date(1999, 1, 1)
        self.set_end_date(2026, 10, 30)
        self.set_cash(100_000)
        self.set_benchmark("SPY")

        try:
            self.slippage_bps = float(self.get_parameter("slippage_bps") or 5)
        except (TypeError, ValueError):
            self.slippage_bps = 5.0
        if self.slippage_bps not in (5.0, 10.0):
            raise ValueError("slippage_bps 只能设为 5 或 10")

        self.set_security_initializer(self._initialize_security)
        self.universe_settings.resolution = Resolution.DAILY
        self.universe_settings.data_normalization_mode = DataNormalizationMode.TOTAL_RETURN
        self.universe_settings.asynchronous = False
        self.universe_settings.schedule.on(self.date_rules.month_start())

        self.spy = self.add_equity(
            "SPY", Resolution.DAILY,
            data_normalization_mode=DataNormalizationMode.TOTAL_RETURN
        ).symbol
        self.qqq = self.add_equity(
            "QQQ", Resolution.DAILY,
            data_normalization_mode=DataNormalizationMode.TOTAL_RETURN
        ).symbol
        self.add_universe(self._select_universe)

        self._targets = []
        self._selection_attempts = 0
        self._selection_failures = 0
        self._rebalance_count = 0
        self._last_candidate_count = 0
        self._qqq_start = None
        self._qqq_end = None
        self._qqq_start_date = None
        self._qqq_end_date = None
        self._aligned_strategy_start_value = None
        self._aligned_strategy_end_value = None
        self.schedule.on(
            self.date_rules.month_start(self.spy),
            self.time_rules.after_market_open(self.spy, 10),
            self._rebalance,
        )

    def _initialize_security(self, security):
        security.set_fee_model(SchwabEquityFeeModel())
        security.set_slippage_model(BasisPointSlippageModel(self.slippage_bps))

    def _statement_metrics(self, stock):
        try:
            statements = stock.financial_statements
            income = statements.income_statement
            cash_flow = statements.cash_flow_statement
            balance = statements.balance_sheet

            net_income = income.net_income
            operating_cash_flow = cash_flow.operating_cash_flow
            total_assets = balance.total_assets
            if not (net_income.has_value and operating_cash_flow.has_value and total_assets.has_value):
                return None

            net_income_value = float(net_income.twelve_months)
            operating_cash_flow_value = float(operating_cash_flow.twelve_months)
            assets_value = float(total_assets.twelve_months)

            income_end = income.period_ending_date.twelve_months
            cash_flow_end = cash_flow.period_ending_date.twelve_months
            balance_end = balance.period_ending_date.twelve_months
            period_ends = (income_end, cash_flow_end, balance_end)
            ages_in_days = [(self.time - period_end).days for period_end in period_ends]
            if min(ages_in_days) < 0 or max(ages_in_days) > 180:
                return None
            if assets_value <= 0:
                return None
            if max(
                abs((income_end - cash_flow_end).days),
                abs((income_end - balance_end).days),
            ) > 90:
                return None
            if not all(map(math.isfinite, (net_income_value, operating_cash_flow_value, assets_value))):
                return None

            return -(net_income_value - operating_cash_flow_value) / assets_value
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _percentile_ranks(values):
        ordered = sorted(values.items(), key=lambda item: (item[1], item[0].value))
        if len(ordered) < 2:
            return {symbol: 0.5 for symbol, _ in ordered}
        denominator = len(ordered) - 1
        return {symbol: rank / denominator for rank, (symbol, _) in enumerate(ordered)}

    def _select_universe(self, fundamentals):
        if self.time.month not in self.REBALANCE_MONTHS:
            return Universe.UNCHANGED

        self._selection_attempts += 1
        liquid = [
            stock for stock in fundamentals
            if stock.has_fundamental_data
            and stock.price >= self.MIN_PRICE
            and stock.dollar_volume >= self.MIN_DOLLAR_VOLUME
        ]
        liquid = sorted(liquid, key=lambda stock: stock.dollar_volume, reverse=True)[:self.UNIVERSE_SIZE]

        accrual = {}
        for stock in liquid:
            score = self._statement_metrics(stock)
            if score is not None:
                accrual[stock.symbol] = score
        if len(accrual) < self.MAX_POSITIONS:
            self._targets = []
            self._selection_failures += 1
            self._last_candidate_count = len(accrual)
            return []

        symbols = list(accrual)
        history = self.history(
            symbols,
            260,
            Resolution.DAILY,
            data_normalization_mode=DataNormalizationMode.TOTAL_RETURN,
        )
        if history.empty:
            self._targets = []
            self._selection_failures += 1
            self._last_candidate_count = 0
            return []

        momentum = {}
        for symbol in symbols:
            try:
                closes = history.loc[symbol]["close"].dropna().to_numpy(dtype=float)
            except (KeyError, TypeError, ValueError):
                continue
            if len(closes) >= 253 and closes[-253] > 0:
                momentum[symbol] = closes[-22] / closes[-253] - 1.0

        common = set(accrual).intersection(momentum)
        if len(common) < self.MAX_POSITIONS:
            self._targets = []
            self._selection_failures += 1
            self._last_candidate_count = len(common)
            return []

        accrual_rank = self._percentile_ranks({symbol: accrual[symbol] for symbol in common})
        momentum_rank = self._percentile_ranks({symbol: momentum[symbol] for symbol in common})
        ranked = sorted(
            common,
            key=lambda symbol: (
                -(0.5 * accrual_rank[symbol] + 0.5 * momentum_rank[symbol]),
                symbol.value,
            ),
        )
        self._targets = ranked[:self.MAX_POSITIONS]
        self._last_candidate_count = len(common)
        return self._targets

    def _rebalance(self):
        if self.time.month not in self.REBALANCE_MONTHS:
            return

        self._rebalance_count += 1
        if len(self._targets) < self.MAX_POSITIONS:
            return
        weight = min(self.TARGET_EXPOSURE / len(self._targets), 0.0199)
        targets = [PortfolioTarget(symbol, weight) for symbol in self._targets]
        self.set_holdings(targets, liquidate_existing_holdings=True)

    def on_data(self, data):
        if data.bars.contains_key(self.qqq):
            close = float(data.bars[self.qqq].close)
            if self._qqq_start is None:
                self._qqq_start = close
                self._qqq_start_date = self.time.date()
                self._aligned_strategy_start_value = float(self.portfolio.total_portfolio_value)
            self._qqq_end = close
            self._qqq_end_date = self.time.date()
            self._aligned_strategy_end_value = float(self.portfolio.total_portfolio_value)

    def on_end_of_algorithm(self):
        self.log(
            f"半年调仓摘要：调仓次数 {self._rebalance_count}；"
            f"选股次数 {self._selection_attempts}；选股失败 {self._selection_failures}；"
            f"末次共同覆盖 {self._last_candidate_count} 只；"
            f"单边滑点 {self.slippage_bps:.0f}bp；单股上限 1.99%"
        )
        if self._qqq_start and self._qqq_end and self._qqq_start_date and self._qqq_end_date:
            qqq_return = self._qqq_end / self._qqq_start - 1.0
            years = max((self._qqq_end_date - self._qqq_start_date).days / 365.25, 1.0 / 365.25)
            qqq_cagr = (1.0 + qqq_return) ** (1.0 / years) - 1.0
            strategy_return = (
                self._aligned_strategy_end_value / self._aligned_strategy_start_value - 1.0
            )
            strategy_cagr = (1.0 + strategy_return) ** (1.0 / years) - 1.0
            self.log(
                f"共同区间 {self._qqq_start_date} 至 {self._qqq_end_date}；"
                f"组合总收益 {strategy_return:.2%}、年化 {strategy_cagr:.2%}；"
                f"QQQ总收益 {qqq_return:.2%}、年化 {qqq_cagr:.2%}"
            )
        self.log(f"策略单边滑点设定 {self.slippage_bps:.0f}bp；每只股票目标权重低于 2%")
