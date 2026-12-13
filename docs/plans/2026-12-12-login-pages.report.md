# superlite build report

projection: fixed forecast saved at lint 2026-12-12T18:50:58 (plan edited since)

                         Projected    Actual  Delta
wall-clock (min)              20.4    1564.8  +1544.5 (+7575%)
agent cost (USD, +rework)      0.67      1.90  +1.22 (+182%)
task-minutes                  46.9     386.2  +339.3 (+723%)
agents                           6        13  +7 (+117%)
feature flow (login-pages): two builds
  prototype   time 15.6 -> 465.0 min, cost $0.39 -> $2.97 (156% of the integration, cap 25%)
  integration time 20.4 -> 1564.8 min, cost $0.67 -> $1.90
cost split: agents $1.83, rework $0.06, coordinator $18.17, total $20.07
concurrency: peak 7 at once (projected 5); critical path actual T0; projected T2 > T6 (20.4 min)
model mix: haiku 3 tasks $0.38, sonnet 7 tasks $1.51, coordinator opus $18.17, coordinator sonnet $0.00
quality: tests 236 passed, 7 failed; first-time pass n/a; rework dispatches 1; open incidents 49

task  model      pred  actual  delta             cost
T2    sonnet     14.9     0.8  -14.1 (-94%)    $0.263
T1    haiku      10.2     0.8  -9.4 (-92%)     $0.144
T6    sonnet      5.4     1.6  -3.8 (-70%)     $0.230
T4    sonnet      5.4     1.7  -3.8 (-69%)     $0.090
T3    sonnet      5.4     1.7  -3.7 (-68%)     $0.173
(+5 smaller misses; `superlite-cli report --json` lists all)

agent cost table:
| agent | model | wall_min | tokens | usd |
| --- | --- | --- | --- | --- |
| a1948735987d18eca | haiku | 0.5471 | 139334 | 0.005 |
| a1ea5f0af9bc2742c | haiku | 0.7621 | 254753 | 0.008 |
| a217aeee68f97c0e2 | sonnet | 0.6378 | 176723 | 0.1097 |
| a2c3bd8a4f3a10242 | sonnet | 1.7017 | 149415 | 0.0896 |
| a2fae5536b2e7b563 | sonnet | 0.3009 | 64286 | 0.0514 |
| a4430f2feaf193929 | sonnet | 0.4334 | 121348 | 0.0626 |
| a6451ce9c03d5e8e9 | sonnet | 29951994.3004 | 2254949 | 1.3301 |
| a76c1440e218615cc | haiku | 0.4272 | 73228 | 0.0042 |
| aa242e889d9c8c611 | sonnet | 0.4175 | 112951 | 0.0699 |
| ac316f04ee3943f44 | haiku | 1.8374 | 403443 | 0.0151 |
| ace5f2ad97273d1a0 | opus | 0.4022 | 34075 | 0.1793 |
| ad923de5e3f12dffb | sonnet | 1.7332 | 431576 | 0.1731 |
| af53871e2652c648e | sonnet | 0.184 | 33024 | 0.0352 |
| totals |  | 29952003.6849 | 4249105 | 2.1332 |
cost source: est

trend (last 10 runs): first-time pass n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a; findings 4 -> 6 -> 7 -> 0 -> 0 -> 5 -> 0 -> 0 -> 0 -> 0; rework+fixer cost 0% -> 3% -> 0% -> 0% -> 0% -> 4% -> 66% -> 37% -> 0% -> 4%
lessons: 30 cached, 0 proven
takeaway: ran 7575% slower than projected; cost 182% over; biggest miss T2
