# superlite build report

projection: fixed forecast saved at lint 2026-12-21T04:24:03 (plan edited since)

                         Projected    Actual  Delta
wall-clock (min)              14.3      32.7  +18.3 (+128%)
agent cost (USD, +rework)      1.33      3.12  +1.79 (+135%)
task-minutes                 119.7      80.7  -39.0 (-33%)
agents                          17        19  +2 (+12%)
feature flow (git-host-credentials): two builds
  prototype   time 21.1 -> 15.6 min, cost $0.72 -> $0.88 (28% of the integration, cap 25%)
  integration time 14.3 -> 32.7 min, cost $1.33 -> $3.12
cost split: agents $2.68, rework $0.44, coordinator $14.09, total $17.21
concurrency: peak 9 at once (projected 10); critical path actual T7; projected T1 > T16 (14.3 min)
model mix: haiku 1 tasks $0.02, sonnet 10 tasks $2.91, unknown 2 tasks $0.19, coordinator opus $14.09
quality: tests 1380 passed, 0 failed; first-time pass n/a; rework dispatches 5; open incidents 4

task  model      pred  actual  delta             cost
T13   sonnet      7.2    28.3  +21.0 (+291%)   $0.652
T9    ?           6.9     0.0  -6.9 (-100%)    $0.107
T11   ?           6.8     0.0  -6.8 (-100%)    $0.080
T14   sonnet      7.0    13.6  +6.7 (+96%)     $0.212
T16   sonnet      7.1     1.6  -5.5 (-78%)     $0.255
(+8 smaller misses; `superlite-cli report --json` lists all)

agent cost table:
| agent | model | wall_min | tokens | usd |
| --- | --- | --- | --- | --- |
| a00e3006eb07167e2 | sonnet | 2.0783 | 150150 | 0.1293 |
| a07d2440bc869378f | haiku | 3.6486 | 352514 | 0.0153 |
| a26ed5e1957acc0e0 | sonnet | 2.4019 | 224272 | 0.1127 |
| a30617ffd9051f63c | sonnet | 29964080.9563 | 0 | 0.0 |
| a50f4a78e5c9c7931 | sonnet | 5.9916 | 460859 | 0.251 |
| a50fe14d1ff970e50 | sonnet | 6.2457 | 539779 | 0.3286 |
| a722498976a2a7747 | sonnet | 29964116.4645 | 0 | 0.0 |
| a73cb23fd666d7052 | sonnet | 1.0617 | 76516 | 0.0573 |
| a8812ff6b1b2fd987 | sonnet | 0.8768 | 112414 | 0.1072 |
| a95db7fe2ccccdc10 | opus | 0.3971 | 28669 | 0.1369 |
| a98963eebb073b503 | sonnet | 3.3348 | 756388 | 0.3008 |
| aa7a5fec756f941d0 | sonnet | 29964114.1827 | 2222268 | 0.6522 |
| ac4e47e5927695881 | sonnet | 1.3196 | 105298 | 0.0821 |
| acb7f2c13c77da1c4 | sonnet | 29964097.0849 | 823024 | 0.4514 |
| acf81397315250919 | sonnet | 13.6244 | 403118 | 0.2118 |
| ad3cc5b006e2be1d4 | sonnet | 3.813 | 237118 | 0.1562 |
| ad918026e8c577a50 | haiku | 5.9784 | 482042 | 0.0181 |
| ada15ae0676fb3de2 | sonnet | 0.7797 | 90303 | 0.0796 |
| af76933b8c0cac900 | sonnet | 2.2351 | 240493 | 0.1626 |
| totals |  | 119856462.4751 | 7305225 | 3.2531 |
cost source: est

trend (last 6 runs): first-time pass n/a -> n/a -> n/a -> n/a -> n/a -> n/a; findings 0 -> 0 -> 0 -> 3 -> 0 -> 1; rework+fixer cost 5% -> 15% -> 8% -> 8% -> 32% -> 14%
lessons: 14 cached, 0 proven
takeaway: ran 128% slower than projected; cost 135% over; biggest miss T13
