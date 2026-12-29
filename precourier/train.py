"""Cold-start training on the synthetic world: `python -m precourier.train`.

Offline only, like the backtest: it joins generated orders to their outcomes.
A model trained here has learned the simulator, not a merchant's buyers.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from typing import Any, Dict, List, Optional, Sequence

from . import ml
from .backtest import _score
from .config import MerchantConfig
from .domain import ActionKind
from .worldgen import WorldSpec
from .worldgen.experiment import generate, respond


def synthetic_examples(seed: int, n_orders: int) -> List[Any]:
    spec = WorldSpec(seed=seed, n_orders=n_orders, n_buyers=max(1, n_orders // 2))
    cfg = MerchantConfig(merchant_id="train", monthly_incentive_budget_paise=0,
                         origin_pincode=spec.origin_pincode)
    examples = []
    with tempfile.TemporaryDirectory() as directory:
        with generate(spec, os.path.join(directory, "truth.db")) as world:
            truths = world.truths()
            for raw in world.orders:
                _, _, features, score = _score(cfg, raw)
                outcome = respond(spec, truths[str(raw.id)],
                                  ActionKind.NO_ACTION)
                examples.append((features.first_pass_mapping(),
                                 score.p_rto_ppm, int(outcome.returned)))
    return examples


def train_synthetic(seed: int = 42, n_orders: int = 6000) -> Dict[str, Any]:
    result = ml.train(synthetic_examples(seed, n_orders))
    result["provenance"] = "synthetic_world"
    return result


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--orders", type=int, default=6000)
    parser.add_argument("--out", default="var/model.json")
    args = parser.parse_args(argv)
    result = train_synthetic(args.seed, args.orders)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(result, handle)
    for name, m in result["metrics"].items():
        print("%-18s brier %.4f  ece %.4f  auc %.3f" % (
            name, m["brier_ppm"] / 1e6, m["ece_ppm"] / 1e6, m["auc_ppm"] / 1e6))
    print("winner: %s  promotable: %s  (synthetic data)  -> %s"
          % (result["winner"], result["promotable"], args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
