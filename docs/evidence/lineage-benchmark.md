| graph | query | recursive CTE p50 / p95 (ms) | closure p50 / p95 (ms) | rows |
|---|---|---|---|---|
| chain-500 (125,250 closure rows) | all descendants | 9.55 / 10.15 | 0.30 / 0.47 | 500 |
| chain-500 (125,250 closure rows) | all ancestors | 9.49 / 10.57 | 0.21 / 0.28 | 500 |
| chain-500 | first page (100) by depth, closure only | n/a | 0.16 / 0.23 | 100 |
| fanout-20k (60,000 closure rows) | all descendants | 57.80 / 67.33 | 1.92 / 4.70 | 40,000 |
| fanout-20k (60,000 closure rows) | all ancestors | 0.14 / 0.22 | 0.10 / 0.13 | 2 |
| fanout-20k | first page (100) by depth, closure only | n/a | 0.14 / 0.21 | 100 |
| diamonds-200 (180,100 closure rows) | all descendants | 10.02 / 10.86 | 0.24 / 0.29 | 600 |
| diamonds-200 (180,100 closure rows) | all ancestors | 12.15 / 14.13 | 0.22 / 0.28 | 600 |
| diamonds-200 | first page (100) by depth, closure only | n/a | 0.14 / 0.22 | 100 |
