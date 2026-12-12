# STATUS: built locally, not submitted

Competition: Pump.fun Paper Sprint: Free Entry, Six Hours, Top 10 Paid
(pumpfun-replay/v2, closes 2026-12-13T18:10Z, free entry).
Guardrails: round trip >= 0.01 SOL on >= 20 coins, max drawdown <= 50%,
net PnL > 0 to be prize-eligible. 10 SOL paper capital, 5 open
positions, buys capped at 1% of real reserves, 2-slot latency.

## Strategy (Early, Not First)
Young coins (<=3000 slots) with 5-15 SOL real reserves reached over
10+ trades from 6+ distinct buyers, creator buying <= 2 SOL, price
>=1.25x first sight, fast EMA >= slow EMA, within 8% of sampled high.
Stake 0.04 SOL. Exits: sell 40% at 2x, half the rest at 4x, trail 25%
under peak once up 60%, hard stop -35%, time stop 6000 slots if peak
< 1.3x, EMA-rollover exit. One buy per mint; bars relax at 15k/30k
elapsed slots if fewer than 20 mints traded.

Iteration note: v1 (breakout chase, 0.5 SOL stakes) scored -6.08 SOL
on the dev replay over 227 coins. Analysis of the dev dataset showed
fills land two slots after the signal near local tops, and curves that
reach a few SOL in 1-2 trades are usually one wallet marking price up.
Broad-buyer filtering plus small tickets cut the dev loss by ~88%.

## Local verification
- Synthetic streams: uptrend -> buy 0.04 SOL -> ladder sell -> trailing
  sell-all; chop -> 31 replies, no orders; all replies valid protocol
  JSON, terminates on done/EOF, empty stdin exits cleanly.
- Kit grade-local (process driver, Python 3.12 aliased as 3.13 locally;
  server uses pinned 3.13): finished, net PnL -0.737 SOL, 226 fills /
  109 coins, win rate 13.8%, max drawdown 8.5%, guardrails met,
  regrade reproduced byte for byte. Dev PnL is negative: this bot
  limits damage and keeps lottery upside, it does not beat cash on
  the dev window.

## Remaining for parent
Transcript bundle, GitHub repo
ZangBanzi/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c-entry,
About/topics, submit. Nothing pushed or submitted by this builder.
