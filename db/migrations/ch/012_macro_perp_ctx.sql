-- trade.xyz's index, FX and commodity perps (labels/stock_perps_excluded.txt, live ones only) every 60 s
-- (venue-arb.perps): contexts only, no books, no basis (no stock reference). Same columns as stock_perp_ctx; no TTL,
-- like crypto_perp_ctx, since the terminal reads overnight and weekend marks from it (about 0.9 MB a day).
CREATE TABLE IF NOT EXISTS venue_arb.macro_perp_ctx (
    ts DateTime64(3, 'UTC'),
    symbol LowCardinality(String),
    mark Float64,
    oracle Float64,
    mid Nullable(Float64),
    funding_h Float64,
    premium Nullable(Float64),
    open_interest Float64,
    day_volume_usd Float64,
    growth_mode UInt8
) ENGINE = MergeTree
PARTITION BY toYYYYMM(ts)
ORDER BY (symbol, ts);
