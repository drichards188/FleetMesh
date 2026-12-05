"""The headless simulator's Python side (evaluation only).

    sim.py          the `fleetmesh-headless` process client and the session adapter for agents
    latency.py      the latency-charged clock's constants (latency.toml)
    provenance.py   what an episode was made from, beyond the code at a commit
    v2/stats.py     the statistics of the scoring (situations as the unit, bootstrap, sign tests)
    run.py          one delivery scenario under an arm, written as a run directory
    arms.py         who decides for the person: nobody, or a script (approve all, reject all, or
                    the careful operator's rule table, careful.toml)
    operator_ai.py  the ai arm: a model makes every operator decision (operator_prompt.md)
    officer.py      the AI watch officer beside any arm (`--officer ai|fake`), on the run's clock
    mcp_relay.py    the officer's CLI's `/mcp`, answered by the episode's own MCP service
    batch.py        scenarios x seeds x scales x variants x arms, then eval.measure.compare
    batches/        batch configurations (first-measure.toml, scale-sweep.toml)

MODEL RESULTS ONLY: an operator here is a script or a model with stated parameters. Nothing here
is human data or evidence about people. The measures are eval/measure's (its METRICS.md).
"""

from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
