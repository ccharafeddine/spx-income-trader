"""Daily Income sizing must never risk more than the daily loss budget.

When a single contract's max risk exceeds the daily loss budget
(account size x max_daily_loss_pct), Daily Income sizing returns 0 so the
trade is skipped, instead of forcing min_contracts. When the budget allows
at least one contract, sizing is unchanged. Swing strategies keep their
fixed size.
"""

import random
from datetime import datetime
from pathlib import Path

import pytest
import pytz

from src.backtest.engine import BacktestEngine
from src.core.portfolio_manager import PortfolioManager, StrategyType
from src.models.bar import Bar
from src.models.spread import CreditSpread, OptionLeg, TradeDirection

ET = pytz.timezone('America/New_York')
FIXTURE_CSV = str(Path(__file__).parent / 'fixtures' / 'backtest_sample.csv')


def _pm(tmp_path, **kwargs):
    kwargs.setdefault('min_contracts', 1)
    return PortfolioManager(persistence_path=tmp_path / 'portfolio_state.json', **kwargs)


def _engine(tmp_path, initial_capital, max_daily_loss_pct=2.0):
    from src.backtest.data_loader import load_bars_from_csv
    return BacktestEngine(
        bars_df=load_bars_from_csv(FIXTURE_CSV),
        vix_daily={},
        initial_capital=initial_capital,
        spread_width=5.0,
        max_daily_loss_pct=max_daily_loss_pct,
    )


def _spread(credit=2.50, short=5000.0, long=4995.0):
    dt = ET.localize(datetime(2024, 1, 3, 10, 30))
    return CreditSpread(
        direction=TradeDirection.BULLISH,
        short_leg=OptionLeg(strike=short, option_type='put', action='sell', price=credit + 0.5),
        long_leg=OptionLeg(strike=long, option_type='put', action='buy', price=0.5),
        credit_received=credit,
        entry_time=dt,
        expiration=dt.replace(hour=16, minute=0),
    )


# ---------------------------------------------------------------------------
# PortfolioManager.calculate_position_size (live / dry-run path)
# ---------------------------------------------------------------------------

class TestLiveDISizing:

    def test_over_budget_returns_zero(self, tmp_path):
        pm = _pm(tmp_path, account_size=5000, max_daily_loss_pct=2.0,
                 daily_contracts=7, max_contracts=20)
        # Budget $100, one contract risks $500
        assert pm.calculate_position_size(StrategyType.DAILY_INCOME, 500.0) == 0

    def test_within_budget_returns_at_least_one(self, tmp_path):
        pm = _pm(tmp_path, account_size=50000, max_daily_loss_pct=2.0,
                 daily_contracts=7, max_contracts=20)
        # Budget $1,000 / $500 = 2 contracts
        assert pm.calculate_position_size(StrategyType.DAILY_INCOME, 500.0) == 2

    def test_exact_budget_boundary_allows_one(self, tmp_path):
        pm = _pm(tmp_path, account_size=25000, max_daily_loss_pct=2.0,
                 daily_contracts=7, max_contracts=20)
        # Budget $500 == risk of one contract: exactly affordable
        assert pm.calculate_position_size(StrategyType.DAILY_INCOME, 500.0) == 1
        # One cent more risk tips it over the budget
        assert pm.calculate_position_size(StrategyType.DAILY_INCOME, 500.01) == 0

    def test_higher_min_contracts_does_not_override_budget(self, tmp_path):
        pm = _pm(tmp_path, account_size=5000, max_daily_loss_pct=2.0,
                 daily_contracts=7, max_contracts=20, min_contracts=3)
        assert pm.calculate_position_size(StrategyType.DAILY_INCOME, 500.0) == 0

    def test_buying_power_can_still_reduce_to_zero(self, tmp_path):
        pm = _pm(tmp_path, account_size=50000, max_daily_loss_pct=2.0,
                 daily_contracts=7, max_contracts=20)
        assert pm.calculate_position_size(
            StrategyType.DAILY_INCOME, 500.0, available_buying_power=100.0) == 0

    @pytest.mark.parametrize('strategy', [
        StrategyType.TAG_N_TURN, StrategyType.ORB, StrategyType.BNB,
    ])
    def test_swing_strategies_unchanged(self, tmp_path, strategy):
        pm = _pm(tmp_path, account_size=5000, max_daily_loss_pct=2.0,
                 swing_contracts=2, max_contracts=20)
        assert pm.calculate_position_size(strategy, 500.0) == 2

    def test_random_sizes_never_exceed_budget(self, tmp_path):
        rng = random.Random(20261225)
        for _ in range(300):
            account = rng.uniform(1000, 250000)
            pct = rng.uniform(0.5, 5.0)
            risk = rng.uniform(50, 1500)
            pm = _pm(tmp_path, account_size=account, max_daily_loss_pct=pct,
                     daily_contracts=7, max_contracts=20)
            n = pm.calculate_position_size(StrategyType.DAILY_INCOME, risk)
            budget = account * pct / 100
            if risk > budget:
                assert n == 0
            else:
                assert n >= 1
                assert n * risk <= budget + 1e-9

    def test_display_summary_shows_zero_when_di_would_skip(self, tmp_path):
        pm = _pm(tmp_path, account_size=5000, max_daily_loss_pct=2.0,
                 spread_width=5.0, daily_contracts=7, max_contracts=20)
        # Worst-case risk per contract = $5 x 100 = $500 > $100 budget
        assert pm.get_calculated_di_contracts() == (0, 7)
        pm_ok = _pm(tmp_path, account_size=50000, max_daily_loss_pct=2.0,
                    spread_width=5.0, daily_contracts=7, max_contracts=20)
        assert pm_ok.get_calculated_di_contracts() == (2, 7)


# ---------------------------------------------------------------------------
# BacktestEngine._calculate_di_position_size (backtest path)
# ---------------------------------------------------------------------------

class TestBacktestDISizing:

    def test_over_budget_returns_zero(self, tmp_path):
        engine = _engine(tmp_path, initial_capital=5000)
        engine.broker.balance = 5000.0  # budget $100
        assert engine._calculate_di_position_size(500.0) == 0

    def test_within_budget_returns_at_least_one(self, tmp_path):
        engine = _engine(tmp_path, initial_capital=50000)
        engine.broker.balance = 50000.0  # budget $1,000
        assert engine._calculate_di_position_size(500.0) == 2

    def test_exact_budget_boundary_allows_one(self, tmp_path):
        engine = _engine(tmp_path, initial_capital=25000)
        engine.broker.balance = 25000.0  # budget $500
        assert engine._calculate_di_position_size(500.0) == 1
        assert engine._calculate_di_position_size(500.01) == 0

    def test_entry_skipped_when_one_contract_exceeds_budget(self, tmp_path, monkeypatch):
        engine = _engine(tmp_path, initial_capital=5000)
        engine.broker.balance = 5000.0
        spread = _spread(credit=2.50)  # max risk = (5 - 2.50) x 100 = $250 > $100
        assert spread.max_risk == 250.0
        monkeypatch.setattr(engine.broker, 'get_options_chain', lambda *a, **k: {5000.0: {}})
        monkeypatch.setattr(engine.strategy, 'construct_spread', lambda *a, **k: spread)
        placed = []
        monkeypatch.setattr(engine.broker, 'place_spread_order',
                            lambda *a, **k: placed.append(a) or 'X')

        bar_dt = ET.localize(datetime(2024, 1, 3, 10, 30))
        bar = Bar(timestamp=bar_dt, open=5000.0, high=5005.0, low=4998.0, close=5003.0)
        ok = engine._execute_0dte_entry(bar, bar_dt, TradeDirection.BULLISH, 15.0)

        assert ok is False
        assert placed == []
        assert engine._0dte_trade is None
        assert engine.risk_budget_skips == 1

    def test_entry_placed_when_within_budget(self, tmp_path, monkeypatch):
        engine = _engine(tmp_path, initial_capital=50000)
        engine.broker.balance = 50000.0
        spread = _spread(credit=2.50)  # $250 risk <= $1,000 budget
        monkeypatch.setattr(engine.broker, 'get_options_chain', lambda *a, **k: {5000.0: {}})
        monkeypatch.setattr(engine.strategy, 'construct_spread', lambda *a, **k: spread)

        bar_dt = ET.localize(datetime(2024, 1, 3, 10, 30))
        bar = Bar(timestamp=bar_dt, open=5000.0, high=5005.0, low=4998.0, close=5003.0)
        ok = engine._execute_0dte_entry(bar, bar_dt, TradeDirection.BULLISH, 15.0)

        assert ok is True
        assert engine._0dte_trade is not None
        assert engine._0dte_trade.quantity >= 1
        assert engine.risk_budget_skips == 0
