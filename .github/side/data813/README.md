# CPU time of handlers that wait (#813): raw samples

Each `runN-wait813-K.jsonl.gz` is one hosted runner. All samples of the baseline arm are the same binary of f4a8a45a.

- `run2`: run 53037297311, candidate 1376916e (one timer for all waits).
- `run3`: run 53042778313, candidate cf2ddc4e (a due wait is handed over by epoll, not by a new timer interrupt).
- `run4`: run 53047902208, candidate 25532a2c (the timer is never set for less than 50 us). Runner 2 hung in `apt-get`.
- `futex`: run 53052687090 (branch `measure/813-locks`), futex calls at 20 ms.

`python3 stages.py .` prints the stages. `rule.py` needs the files of one run in a directory of their own.
