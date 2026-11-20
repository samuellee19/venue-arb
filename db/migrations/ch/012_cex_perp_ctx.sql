-- OKX and Deribit perp contexts for the coins Hyperliquid's main dex also lists, with the same-tick Hyperliquid row
-- (venue = 'hyperliquid'), every 5 minutes (venue-arb.cex_perps). OWNER-ONLY: nothing published reads it.
-- Prices are USD per one unit of the Hyperliquid coin (kPEPE = 1000 PEPE): raw venue price = value / (usd_per_quote *
-- px_scale). funding_h is a fraction per hour, open_interest and day_volume_usd are USD, spread_bps is the venue's
-- top-of-book spread (NULL for Hyperliquid, whose contexts carry no book). See venue_arb/cex_perps.py.
CREATE TABLE IF NOT EXISTS venue_arb.cex_perp_ctx (
    ts DateTime64(3, 'UTC'),
    venue LowCardinality(String),
    symbol LowCardinality(String),
    coin LowCardinality(String),
    quote LowCardinality(String),
    px_scale Float64,
    usd_per_quote Float64,
    mark Float64,
    index_px Nullable(Float64),
    mid Nullable(Float64),
    funding_h Nullable(Float64),
    premium Nullable(Float64),
    open_interest Nullable(Float64),
    day_volume_usd Nullable(Float64),
    spread_bps Nullable(Float64)
) ENGINE = MergeTree
PARTITION BY toYYYYMM(ts)
ORDER BY (coin, venue, symbol, ts);
