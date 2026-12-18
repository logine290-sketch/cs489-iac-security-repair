| Metric | Baseline | Agent |
|---|---|---|
| Verified fix rate (%) | 71.6 ± 0.7 | 83.4 ± 0.6 |
| Finding gone, scanner check only (%) | 80.0 ± 0.6 | 87.2 ± 0.9 |
| Repairs that are not valid HCL | 1.0 ± 0.0 | 0.0 ± 0.0 |
| Repairs with new terraform validate errors | 30.0 ± 2.0 | 13.3 ± 3.1 |
| New findings introduced | 208.3 ± 2.9 | 199.3 ± 11.0 |
| Escalated to a person | 0.0 ± 0.0 | 23.3 ± 2.1 |
| Model calls per finding | 1.00 ± 0.00 | 3.84 ± 0.05 |
| Seconds per finding | 0.84 ± 0.01 | 6.29 ± 0.08 |
| Model cost per run (USD) | 0.088 ± 0.000 | 0.561 ± 0.007 |
| Run time on the worker (minutes) | 6.6 ± 0.2 | 11.2 ± 0.5 |

Difference in verified fix rate: 11.8 points (95% interval 8.1 to 15.6), 358 findings, 3 runs per approach.
