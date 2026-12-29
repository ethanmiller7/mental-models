# Mental Models V3.3

Zero-API, $0-hardened, self-learning sports intelligence platform built for **Polymarket US** on **Cloudflare Workers + D1**.

## Architecture Highlights (V3.3 Foundation)
- **Zero-Waste $0 D1 Storage:** Daily live slates store as 1 compact JSON snapshot per sport (`SLATE_<SPORT>` in `kv_state`), keeping D1 writes under `<1%` of Cloudflare's 100,000/day free cap even across all 6 sports.
- **Complete 6-Category Signal Classification:** Every market receives an exact category (`Favorite Edge`, `Underdog Value`, `Longshot · Watch`, `Likely Winner · Overpriced`, `Coin Flip · Pass`, or `Pass · No Edge`).
- **Anti-Fake-Edge Market Shrinkage:** Liquid Polymarket US books anchor raw bottom-up projections unless a confirmed `OUT` injury shock explains the divergence.
- **Unbiased Full-Slate Self-Learning (`training_games`):** Logs every game on the slate (including `PASS` games) with closing Polymarket prices so Ridge-regularized weight updates train on 100% of games with zero selection bias.
