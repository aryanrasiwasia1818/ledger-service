#!/usr/bin/env bash
# A 2-minute guided tour of the Ledger API.
# Prerequisite: the API is running (./run.sh) on http://127.0.0.1:8000
set -euo pipefail
BASE="${LEDGER_URL:-http://127.0.0.1:8000}"

step() { echo; echo "=== $1"; }

step "1. Create accounts: platform cash (asset) + two user wallets (liabilities)"
curl -s -X POST "$BASE/v1/accounts" -H 'Content-Type: application/json' \
  -d '{"id":"cash","name":"Platform Cash","type":"asset","currency":"USD"}' | python3 -m json.tool
curl -s -X POST "$BASE/v1/accounts" -H 'Content-Type: application/json' \
  -d '{"id":"alice","name":"Alice Wallet","type":"liability","currency":"USD"}' | python3 -m json.tool
curl -s -X POST "$BASE/v1/accounts" -H 'Content-Type: application/json' \
  -d '{"id":"bob","name":"Bob Wallet","type":"liability","currency":"USD"}' | python3 -m json.tool

step "2. Fund Alice with \$100.00 (debit cash / credit alice) - note the Idempotency-Key"
curl -s -X POST "$BASE/v1/transfers" -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-fund-1' \
  -d '{"debit_account_id":"cash","credit_account_id":"alice","amount":10000,"currency":"USD","description":"top-up"}' | python3 -m json.tool

step "3. Send the EXACT same request again - replayed, not double-charged"
curl -s -X POST "$BASE/v1/transfers" -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-fund-1' \
  -d '{"debit_account_id":"cash","credit_account_id":"alice","amount":10000,"currency":"USD","description":"top-up"}' | python3 -m json.tool

step "4. Same key, DIFFERENT amount - rejected with 409 (client bug caught)"
curl -s -X POST "$BASE/v1/transfers" -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-fund-1' \
  -d '{"debit_account_id":"cash","credit_account_id":"alice","amount":99999,"currency":"USD"}' | python3 -m json.tool

step "5. Alice pays Bob \$25.00 with a \$0.75 platform fee - one atomic 3-leg transaction"
curl -s -X POST "$BASE/v1/transactions" -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-payment-1' \
  -d '{"legs":[{"account_id":"alice","direction":"debit","amount":2500},{"account_id":"bob","direction":"credit","amount":2425},{"account_id":"cash","direction":"credit","amount":75}],"currency":"USD","description":"payment with fee"}' | python3 -m json.tool

step "6. Overdraft attempt - atomically rejected, no partial writes"
curl -s -X POST "$BASE/v1/transfers" -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-overdraft' \
  -d '{"debit_account_id":"bob","credit_account_id":"alice","amount":99999999,"currency":"USD"}' | python3 -m json.tool

step "7. Reconciliation: balances recomputed from raw entries + trial balance"
curl -s "$BASE/v1/reconciliation" | python3 -m json.tool

step "8. Audit: verify the hash chain and replay history to reconstruct balances"
curl -s "$BASE/v1/audit/verify" | python3 -m json.tool

echo
echo "Tour complete. Interactive API docs: $BASE/docs"
