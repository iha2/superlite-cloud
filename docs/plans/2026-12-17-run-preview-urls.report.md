# superlite build report

projection: fixed forecast saved at lint 2026-12-20T20:33:37 (plan edited since)

                         Projected    Actual  Delta
wall-clock (min)              50.4     171.6  +121.2 (+241%)
agent cost (USD, +rework)      1.23      3.54  +2.32 (+189%)
task-minutes                 106.0      55.3  -50.7 (-48%)
agents                          11        23  +12 (+109%)
feature flow (run-preview-urls): two builds
  prototype   time 21.1 -> 8.2 min, cost $0.64 -> $0.87 (24% of the integration, cap 25%)
  integration time 50.4 -> 171.6 min, cost $1.23 -> $3.54
cost split: agents $3.25, rework $0.29, coordinator $18.42, total $21.96
concurrency: peak 5 at once (projected 4); critical path actual T0 T2 T4; projected T0 > T2 > T3 > T5 > T9 (50.4 min)
model mix: sonnet 11 tasks $3.45, unknown 1 tasks $0.09, coordinator opus $18.42, coordinator sonnet $0.00
quality: tests 1490 passed, 0 failed; first-time pass n/a; rework dispatches 4; open incidents 108

task  model      pred  actual  delta             cost
T9    sonnet     13.8     1.4  -12.5 (-90%)    $0.125
T5    sonnet     14.1     1.8  -12.3 (-87%)    $0.248
T7    ?           6.9     0.0  -6.9 (-100%)    $0.089
T3    sonnet      8.0     2.5  -5.5 (-69%)     $0.284
T2    sonnet      7.7     2.5  -5.2 (-67%)     $0.293
(+7 smaller misses; `superlite-cli report --json` lists all)

agent cost table:
| agent | model | wall_min | tokens | usd |
| --- | --- | --- | --- | --- |
| a0dc21723c109cd6f | sonnet | 29963700.1037 | 0 | 0.0 |
| a22b9ead6a9a9691c | sonnet | 1.732 | 93053 | 0.0908 |
| a277cd87aac43bccf | sonnet | 29963800.949 | 0 | 0.0 |
| a291980e3f5db7782 | sonnet | 1.614 | 88181 | 0.0672 |
| a2a4f3fdd378d4ade | sonnet | 1.0497 | 78843 | 0.0623 |
| a4559cb0f32dc8b87 | sonnet | 1.4802 | 149240 | 0.1118 |
| a6ac952d52f15a748 | sonnet | 0.1731 | 37608 | 0.0487 |
| a7048aec8863d35fb | sonnet | 2.5039 | 196753 | 0.1245 |
| a7a08e168eb125481 | sonnet | 29963613.9441 | 0 | 0.0 |
| a8937cfad098db601 | opus | 0.3953 | 36472 | 0.1827 |
| a92e4c291afc5e44c | sonnet | 54.5283 | 1259205 | 0.5912 |
| a983ad197d0fc6014 | sonnet | 47.9206 | 2040033 | 0.7736 |
| aa9642bd4e818bcd0 | sonnet | 0.9444 | 179626 | 0.1336 |
| aab1c474731fbb2fa | sonnet | 29963646.7693 | 0 | 0.0 |
| aafba48906c558c05 | sonnet | 1.1615 | 104913 | 0.0694 |
| ab1e45ab282655473 | sonnet | 1.0421 | 123487 | 0.0892 |
| ac0f6ac34675ccbdd | opus | 0.4619 | 36209 | 0.1831 |
| ac5c83234e173dec0 | sonnet | 8.8585 | 1376053 | 0.4693 |
| acee22c3165150353 | sonnet | 56.2206 | 2344222 | 1.0195 |
| ad5661d2d0b7647b7 | sonnet | 29963753.9768 | 0 | 0.0 |
| ae08230e842fcea5c | sonnet | 44.656 | 740664 | 0.4075 |
| aebfd1aba81b44663 | sonnet | 29963643.7649 | 0 | 0.0 |
| af5f31119c83c97bb | sonnet | 29963638.8705 | 0 | 0.0 |
| totals |  | 209746023.1204 | 8884562 | 4.4244 |
cost source: est

trend (last 4 runs): first-time pass n/a -> n/a -> n/a -> n/a; findings 0 -> 0 -> 0 -> 3; rework+fixer cost 5% -> 15% -> 8% -> 8%
lessons: 7 cached, 0 proven
takeaway: ran 241% slower than projected; cost 189% over; biggest miss T9
