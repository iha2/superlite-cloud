# superlite build report

projection: fixed forecast saved at lint 2026-12-21T10:05:24 (plan edited since)

                         Projected    Actual  Delta
wall-clock (min)              14.2      33.2  +18.9 (+133%)
agent cost (USD, +rework)      0.56      1.41  +0.85 (+151%)
task-minutes                  76.1      81.6  +5.5 (+7%)
agents                          10        13  +3 (+30%)
feature flow (git-host-credentials): two builds
  prototype   time 14.3 -> 32.7 min, cost $1.33 -> $3.12 (221% of the integration, cap 25%)
  integration time 14.2 -> 33.2 min, cost $0.56 -> $1.41
cost split: agents $1.37, rework $0.04, coordinator $19.59, total $20.99
concurrency: peak 7 at once (projected 9); critical path actual T8; projected T4 > T9 (14.2 min)
model mix: haiku 3 tasks $0.06, sonnet 6 tasks $1.31, unknown 1 tasks $0.04, coordinator opus $19.59
quality: tests 749 passed, 0 failed; first-time pass n/a; rework dispatches 1; open incidents 30

task  model      pred  actual  delta             cost
T8    sonnet     13.8    31.9  +18.0 (+130%)   $0.295
T1    sonnet      7.0    17.8  +10.7 (+152%)   $0.518
T6    ?           6.8     0.0  -6.8 (-100%)    $0.035
T7    sonnet      6.8     0.8  -6.0 (-88%)     $0.053
T9    sonnet      7.2     1.4  -5.8 (-81%)     $0.076
(+5 smaller misses; `superlite-cli report --json` lists all)

agent cost table:
| agent | model | wall_min | tokens | usd |
| --- | --- | --- | --- | --- |
| a18380a088306752c | sonnet | 29964364.7822 | 0 | 0.0 |
| a3057d7437b257a3c | haiku | 29964430.1973 | 1308330 | 0.0358 |
| a33739c4866ca45da | sonnet | 3.9981 | 327993 | 0.1922 |
| a438183cf3b747c76 | sonnet | 29964442.4351 | 1217834 | 0.4254 |
| a4c175b4088b98172 | sonnet | 29964411.3632 | 0 | 0.0 |
| a4f4a957c9daff160 | sonnet | 29964429.3182 | 375055 | 0.2256 |
| a554e3d71b0e3c30d | opus | 0.4138 | 41001 | 0.1968 |
| a668e360224d83a9c | haiku | 1.2661 | 212392 | 0.0106 |
| a810ab095c1052ef9 | sonnet | 3.7015 | 346610 | 0.1692 |
| aaab95568881b9fea | haiku | 19.1189 | 678162 | 0.0183 |
| aad56b47bb4db72c6 | sonnet | 31.8856 | 901173 | 0.2953 |
| aadb9f4d3642416dc | sonnet | 0.3563 | 36277 | 0.0353 |
| af3045a090c256243 | sonnet | 29964417.1939 | 0 | 0.0 |
| totals |  | 179786556.0302 | 5444827 | 1.6045 |
cost source: est

trend (last 7 runs): first-time pass n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a; findings 0 -> 0 -> 0 -> 3 -> 0 -> 1 -> 0; rework+fixer cost 5% -> 15% -> 8% -> 8% -> 32% -> 14% -> 3%
lessons: 15 cached, 0 proven
takeaway: ran 133% slower than projected; cost 151% over; biggest miss T8
