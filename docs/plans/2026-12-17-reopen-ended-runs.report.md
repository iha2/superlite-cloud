# superlite build report

projection: fixed forecast saved at lint 2026-12-17T12:53:11 (plan edited since)

                         Projected    Actual  Delta
wall-clock (min)              18.7      21.7  +3.0 (+16%)
agent cost (USD, +rework)      0.49      1.51  +1.02 (+209%)
task-minutes                  43.7      25.6  -18.1 (-41%)
agents                           5        12  +7 (+140%)
cost split: agents $1.29, rework $0.22, coordinator $5.02, total $6.53
concurrency: peak 5 at once (projected 4); critical path actual T4 T6; projected T4 > T5 (18.7 min)
model mix: haiku 1 tasks $0.02, sonnet 7 tasks $1.39, unknown 1 tasks $0.09, coordinator opus $5.02
quality: tests 1389 passed, 1 failed; first-time pass n/a; rework dispatches 3; open incidents 6

task  model      pred  actual  delta             cost
T1    sonnet     12.5     0.9  -11.5 (-93%)    $0.104
T4    sonnet     12.6     2.8  -9.8 (-78%)     $0.326
T2    ?           6.2     0.0  -6.2 (-100%)    $0.095
T5    sonnet      6.1     0.4  -5.7 (-94%)     $0.108
T3    sonnet      6.3     4.0  -2.3 (-36%)     $0.394
(+4 smaller misses; `superlite-cli report --json` lists all)

agent cost table:
| agent | model | wall_min | tokens | usd |
| --- | --- | --- | --- | --- |
| a0ede4b7965144517 | sonnet | 1.4183 | 286926 | 0.1536 |
| a262202a9391ebaae | sonnet | 29958852.4296 | 0 | 0.0 |
| a28d6c6f45108aa79 | sonnet | 0.484 | 48555 | 0.0404 |
| a3820c0d7d9168485 | sonnet | 8.0263 | 269384 | 0.2149 |
| a5bc128351acf00a2 | sonnet | 29958855.524 | 170880 | 0.125 |
| a5f5439a3d6402283 | sonnet | 0.5456 | 81886 | 0.0542 |
| ab4b4d88bbb06bea5 | sonnet | 29958830.6756 | 0 | 0.0 |
| ab7c4e1a9f772822b | sonnet | 7.9325 | 859189 | 0.401 |
| acc3a75c64ff3fc95 | haiku | 12.2101 | 765637 | 0.0224 |
| ad405fc48c8b23456 | sonnet | 1.8528 | 315482 | 0.1858 |
| af4c84c4728845bc5 | sonnet | 6.5942 | 694871 | 0.312 |
| affc0f60238f4b0c4 | opus | 0.5485 | 28896 | 0.1527 |
| totals |  | 89876578.2415 | 3521706 | 1.662 |
cost source: est

trend (last 2 runs): first-time pass n/a -> n/a; findings 0 -> 0; rework+fixer cost 5% -> 15%
lessons: 1 cached, 0 proven
takeaway: ran 16% slower than projected; cost 209% over; biggest miss T1
