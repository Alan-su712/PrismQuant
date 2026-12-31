"""核对止损等待期在毫秒边界是否早放或迟放。"""
import pytest

from tests.quant_system.test_meta_carry_paper_orders import market as market
from tests.quant_system.test_paper_cooling_orders import stopped


@pytest.mark.parametrize("entered,now,permitted", [
    (-10799.997, 0.002, False),
    (-10799.997, 0.003, True),
    (-10799.001, 0.998, False),
    (-10799.001, 0.999, True),
])
def test_millisecond_deadline(market, entered, now, permitted):
    stopped(market, entered)
    result = market.run(now)
    assert bool(result["state"]["meta_carry_pending"]) is permitted
