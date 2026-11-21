"""运行财报与动量基线的 51 只股票持仓敏感性检验。"""

import json

import fundamental_momentum_backtest_v32 as model


model.MAX_POSITIONS = 51
model.MAX_WEIGHT = 1.0 / model.MAX_POSITIONS
model.OUTPUT = model.RESULTS / "fundamental_momentum_backtest_20161031_20261030_v33_51pos.json"

result_path = model.run()
result = json.loads(result_path.read_text(encoding="utf-8"))
result["version"] = "FM-RANK-3.28-N51"


def update_descriptions(value):
    if isinstance(value, dict):
        return {key: update_descriptions(item) for key, item in value.items()}
    if isinstance(value, list):
        return [update_descriptions(item) for item in value]
    if isinstance(value, str):
        return (
            value.replace("最多持有67只", "最多持有51只")
            .replace("前134名", "前102名")
            .replace("1/67", "1/51")
            .replace("1.4925%", "1.9608%")
        )
    return value


result = update_descriptions(result)
result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(result_path)
