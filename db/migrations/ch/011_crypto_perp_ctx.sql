-- The main venue's crypto perp contexts every 5 minutes (venue-arb.perps): the open-interest record that Hyperliquid
-- does not publish. Same columns as stock_perp_ctx.
CREATE TABLE IF NOT EXISTS venue_arb.crypto_perp_ctx (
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
