# superlite build report

projection: fixed forecast saved at lint 2026-12-22T22:48:26 (plan edited since)

                         Projected    Actual  Delta
wall-clock (min)              15.7      50.9  +35.3 (+225%)
agent cost (USD, +rework)      1.21      7.35  +6.14 (+508%)
task-minutes                  57.5      81.2  +23.7 (+41%)
agents                          11        20  +9 (+82%)
feature flow (parallel-runs): two builds
  prototype   time 31.1 -> 7.8 min, cost $1.02 -> $1.58 (22% of the integration, cap 25%)
  integration time 15.7 -> 50.9 min, cost $1.21 -> $7.35
cost split: agents $5.13, rework $2.22, coordinator $19.19, total $26.54
concurrency: peak 6 at once (projected 9); critical path actual T2; projected T5 > T6 > T10 (15.7 min)
model mix: haiku 1 tasks $0.00, sonnet 6 tasks $6.13, unknown 2 tasks $1.21, coordinator opus $19.19, coordinator sonnet $0.00
quality: tests 2030 passed, 1 failed; first-time pass 1/1 (100%); rework dispatches 6; open incidents 132

task  model      pred  actual  delta             cost
T5    sonnet      5.2    34.0  +28.7 (+550%)   $1.646
T11   sonnet      5.2    17.7  +12.5 (+238%)   $0.893
T3    sonnet      5.2    15.6  +10.4 (+200%)   $1.088
T6    ?           5.2     0.0  -5.2 (-100%)    $1.079
T8    ?           5.2     0.0  -5.2 (-100%)    $0.135
(+4 smaller misses; `superlite-cli report --json` lists all)

agent cost table:
| agent | model | wall_min | tokens | usd |
| --- | --- | --- | --- | --- |
| a15d73e10da4bb62c | sonnet | 4.2612 | 642679 | 0.4063 |
| a2579f4c3d6e5dbb0 | opus | 9.3419 | 664687 | 0.7699 |
| a4e411e7dfa275698 | haiku | 0.2379 | 51456 | 0.0046 |
| a586079078e53cd28 | sonnet | 13.4621 | 1172511 | 0.4868 |
| a633c24030da692bc | sonnet | 3.9122 | 714705 | 0.467 |
| a647ce538e96f38d5 | sonnet | 12.2773 | 877516 | 0.5733 |
| a6efea121f561db12 | sonnet | 9.2138 | 1124201 | 0.5784 |
| a7afd7361de60e7d4 | sonnet | 4.112 | 618389 | 0.4781 |
| a84354661eac95a57 | opus | 25.8509 | 715641 | 1.8641 |
| a937ff4147675d3f5 | sonnet | 29966652.5444 | 0 | 0.0 |
| aa067829cdcfcab38 | sonnet | 3.7058 | 580205 | 0.4232 |
| aa61d37c1897d0d65 | sonnet | 0.7462 | 110381 | 0.1355 |
| ab1e5a771f0de4fe5 | sonnet | 3.3954 | 734225 | 0.5149 |
| ab44e268fc62fdbf1 | sonnet | 1.0025 | 160727 | 0.1412 |
| ad3a01ff33c9e7eaa | sonnet | 29.7989 | 1796495 | 0.9684 |
| ae23618810af9e587 | sonnet | 29966654.7011 | 0 | 0.0 |
| ae9782ff7b9719b72 | sonnet | 1.6676 | 155019 | 0.1108 |
| aee3804f5acfba2d5 | sonnet | 2.4737 | 230792 | 0.1597 |
| af5a17ae69900eec9 | sonnet | 24.7889 | 3179766 | 1.0674 |
| af75c55cbdb0fb33e | sonnet | 0.5494 | 120550 | 0.0941 |
| totals |  | 59933458.0432 | 13649945 | 9.2437 |
cost source: est

trend (last 10 runs): first-time pass n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> n/a -> 100%; findings 7 -> 0 -> 0 -> 5 -> 0 -> 0 -> 0 -> 0 -> 0 -> 0; rework+fixer cost 0% -> 0% -> 0% -> 4% -> 66% -> 37% -> 0% -> 4% -> 0% -> 30%
lessons: 42 cached, 0 proven
takeaway: ran 225% slower than projected; cost 508% over; biggest miss T5
