# superlite build report

projection: fixed forecast saved at lint 2026-12-26T14:20:19 (plan edited since)

                         Projected    Actual  Delta
wall-clock (min)              41.3     272.0  +230.7 (+559%)
agent cost (USD, +rework)      2.54     10.94  +8.40 (+330%)
task-minutes                 148.0     142.5  -5.4 (-4%)
agents                          16        32  +16 (+100%)
feature flow (done-means-done): two builds
  prototype   time n/a -> n/a min, cost $n/a -> $n/a
  integration time 41.3 -> 272.0 min, cost $2.54 -> $10.94
cost split: agents $9.35, rework $1.59, coordinator $8.25, total $19.19
concurrency: peak 8 at once (projected 8); critical path actual T4 T11; projected T1 > T9 > T10 > T16 (41.3 min)
model mix: sonnet 14 tasks $10.94, coordinator opus $8.25
quality: tests 3011 passed, 3 failed; first-time pass 5/5 (100%); rework dispatches 5; open incidents 51

task  model      pred  actual  delta             cost
T9    sonnet     10.1    40.4  +30.3 (+300%)   $2.962
T13   sonnet     15.0     1.7  -13.3 (-88%)    $0.258
T5    sonnet     10.1    19.4  +9.3 (+92%)     $0.746
T1    sonnet     10.1     1.9  -8.2 (-81%)     $0.347
T4    sonnet     10.1     2.0  -8.1 (-80%)     $0.401
(+9 smaller misses; `superlite-cli report --json` lists all)

agent cost table:
| agent | model | wall_min | tokens | usd |
| --- | --- | --- | --- | --- |
| a1466c7ecead36bc5 | sonnet | 1.05 | 53189 | 0.0666 |
| a17caa0a8ff9a6e7c | sonnet | 98.2688 | 6193715 | 2.876 |
| a203016552ce8786a | sonnet | 4.7721 | 1473333 | 0.7334 |
| a2442a1888f3b5cf2 | sonnet | 29972094.9073 | 0 | 0.0 |
| a43dc4e1f05e4f776 | sonnet | 4.4365 | 1011479 | 0.5476 |
| a48c9540179a67b8f | sonnet | 4.1264 | 839817 | 0.4825 |
| a498b41dd097447dd | sonnet | 5.4512 | 372739 | 0.3759 |
| a4e11c97f84e00a12 | sonnet | 19.3969 | 2280444 | 0.7455 |
| a561fc5a4ed212c0e | sonnet | 5.0079 | 1745953 | 0.6844 |
| a66d2c65a15f18cbe | sonnet | 29971871.6132 | 0 | 0.0 |
| a699dda6c934f1d3c | sonnet | 16.0445 | 2337722 | 0.8257 |
| a720e9a5fa0b5ffbc | sonnet | 2.8563 | 179619 | 0.3164 |
| a74dc659a7b0b1c00 | sonnet | 25.6238 | 1336173 | 0.4625 |
| a7b807b743fa6d4af | sonnet | 9.0061 | 751026 | 0.3895 |
| a811ab571f3fdc2ff | sonnet | 29971804.9591 | 0 | 0.0 |
| a8fce195f9233fd2b | sonnet | 2.0213 | 518940 | 0.4008 |
| a90ffeac2a264de22 | sonnet | 1.7433 | 388194 | 0.2575 |
| a933b30b13623c073 | opus | 0.3548 | 32922 | 0.1712 |
| a972827e15faa3aa2 | sonnet | 29972100.5468 | 0 | 0.0 |
| a9a9eb88c1a1e11c7 | sonnet | 15.3126 | 1042819 | 0.5855 |
| aa1355711c2e21147 | sonnet | 2.3942 | 121258 | 0.0829 |
| aa44276f2a58c310e | sonnet | 29972156.8794 | 0 | 0.0 |
| aa551debda753c9f8 | sonnet | 6.1439 | 530907 | 0.3469 |
| ab332f4ab78985a9e | sonnet | 16.4415 | 3871273 | 1.0245 |
| ab3e55a93025fa18c | sonnet | 29971928.8636 | 0 | 0.0 |
| ab4a6118bf79aa7f0 | sonnet | 17.5739 | 2538939 | 0.9104 |
| ac9589ec9b092b3ae | sonnet | 29971885.2545 | 0 | 0.0 |
| ad71ab217153ce149 | sonnet | 5.8513 | 1045824 | 0.6068 |
| ae1e73f6665a1b4a0 | sonnet | 29971813.4585 | 0 | 0.0 |
| ae691b4dc165e6355 | sonnet | 40.4536 | 4380094 | 2.3766 |
| afb7eab6854be05ef | sonnet | 29971912.6125 | 0 | 0.0 |
| afe44521dad69d9e2 | sonnet | 29971865.1641 | 0 | 0.0 |
| totals |  | 299719738.5899 | 33046379 | 15.2691 |
cost source: est

trend (last 10 runs): first-time pass n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> 100% -> 100%; findings 0 -> 0 -> 5 -> 0 -> 0 -> 0 -> 0 -> 0 -> 0 -> 3; rework+fixer cost 0% -> 0% -> 4% -> 66% -> 37% -> 0% -> 4% -> 0% -> 30% -> 15%
lessons: 45 cached, 0 proven
takeaway: ran 559% slower than projected; cost 330% over; biggest miss T9
