"""Vikrant's Super Heroes - the standing Screener.in queries."""

SUPER_HEROES = {
    "mb_scan": {
        "label": "MB Scan (Multibagger)",
        "description": "Small companies that can 3-5x in 5-7 years. Rejects big/expensive.",
        "query": (
            "Return on capital employed > 20 AND Free cash flow last year > 0 "
            "AND Free cash flow preceding year > 0 AND Debt to equity < 0.5 AND Promoter holding > 40 "
            "AND Change in promoter holding > -2 AND Pledged percentage < 5 AND PEG ratio < 1 "
            "AND Current ratio > 1 AND Debtor days < 60 AND Sales growth 5years > 10 "
            "AND Sales growth 3years > 10 AND Profit growth 5years > 10 AND OPM > 15 "
            "AND OPM last year > 15 AND Profit growth > 0 AND YOY Quarterly profit growth > -30 "
            "AND Net profit last year > 20 AND Market capitalization > 500 AND Price to Earning > 5"
        ),
    },
    "quality_scan": {
        "label": "Quality Scan",
        "description": "Any size, right price. Accepts large compounders MB Scan rejects.",
        "query": (
            "Return on capital employed > 18 AND Return on equity > 15 AND Debt to equity < 0.75 "
            "AND Pledged percentage < 10 AND Sales growth 5years > 8 AND Profit growth 5years > 8 "
            "AND OPM > 12 AND Interest Coverage Ratio > 4 AND Promoter holding > 25 AND Price to Earning < 45 "
            "AND Debtor days < 90 AND Free cash flow last year > 0"
        ),
    },
    "punts": {
        "label": "Punts (Turnaround)",
        "description": "High-risk earnings-inflection bets. Small money you can lose entirely.",
        "query": (
            "Sales growth > 40 AND Profit growth > 50 AND Sales growth 3Years > 15 "
            "AND Change in promoter holding > 0 AND OPM > 10 AND Debt to equity < 1 "
            "AND Pledged percentage < 20 AND Market Capitalization > 200 AND Market Capitalization < 4000 "
            "AND Current price < 500"
        ),
    },
    "deep_value": {
        "label": "Deep Value",
        "description": "Quality business the market currently hates - down 25%+, not a falling knife.",
        "query": (
            "Return on capital employed > 16 AND Debt to equity < 0.6 AND Promoter holding > 45 "
            "AND Pledged percentage < 5 AND Sales growth 5years > 10 AND Price to Earning < 18 "
            "AND Price to book value < 3 AND Profit growth 5years > 10 AND Down from 52w high > 25 "
            "AND Market Capitalization > 500 AND Debtor days < 90 AND Free cash flow last year > 0"
        ),
    },
    "legacy_scan": {
        "label": "Legacy Scan",
        "description": "Already-proven 10-25yr compounders, checked for continued safety.",
        "query": (
            "Return on capital employed > 15 AND Return on equity > 15 "
            "AND Debt to equity < 0.5 AND Promoter holding > 30 AND Pledged percentage < 5 "
            "AND Sales growth 10Years > 12 AND Profit growth 10Years > 12 "
            "AND Dividend Payout Ratio > 15 AND Market Capitalization > 10000"
        ),
    },
    "penny_scan": {
        "label": "Penny Scan",
        "description": "Grade-A micro-caps priced low from neglect, not distress - stricter than every other lens.",
        # This is the "B+" (loosest) sourcing query from the v2 framework
        # update, deliberately - the original strict query (ROCE>20,
        # D/E<0.3, Promoter>50, growth>15, pledge=0, CMP<100) returned zero
        # results, for two confirmed reasons: (1) Screener.in leaves
        # Pledged percentage BLANK/null for genuinely zero-pledge companies
        # rather than storing a literal "0", so an exact "= 0" match
        # silently excludes every truly clean company; (2) "Free cash flow"
        # bare is not a recognized Screener.in field name and silently
        # returns zero results (no error) - live isolation testing found
        # this was the dominant cause (230 candidates -> 0 the moment this
        # clause was added); "Free cash flow last year" is the correct
        # field, same one every other lens already uses. This query sources
        # a candidate pool at the loosest ("B+") thresholds; rag_engine's
        # _penny_scan then classifies each result into Tier A+/A/B+ (or
        # disqualifies it) using the full strict framework - see there.
        "query": (
            "Return on capital employed > 17 AND Debt to equity < 0.4 "
            "AND Pledged percentage < 1 AND Promoter holding > 40 "
            "AND Sales growth 5years > 12 AND Profit growth 5years > 12 "
            "AND Free cash flow last year > 0 AND Market Capitalization > 100 "
            "AND Market Capitalization < 1000"
        ),
    },
}
