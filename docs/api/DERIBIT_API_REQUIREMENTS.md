# Deribit API Requirements — OV1 Initial Venue

## Required interfaces

Deribit currently documents JSON-RPC over WebSocket (recommended), JSON-RPC over HTTP, and FIX. OV1 initially uses JSON-RPC interfaces; FIX/Starbase are out of scope until justified.

## Environments

Test and production are independent. Separate account/API keys are required.

### Testnet

```text
HTTP JSON-RPC:        https://test.deribit.com/api/v2
WebSocket JSON-RPC:   wss://test.deribit.com/ws/api/v2
Public Event stream:  wss://test.deribit.com/den/ws
```

### Production

```text
HTTP JSON-RPC:        https://www.deribit.com/api/v2
WebSocket JSON-RPC:   wss://www.deribit.com/ws/api/v2
Public Event stream:  wss://streams.deribit.com/ws/api/v2
```

Public subscription routing has changed historically; always verify current API documentation before implementation.

## API key policy

- Testnet and production credentials are separate.
- Start with no credential for public/read-only methods.
- Private read-only credentials come before any trading scope.
- Never grant withdrawal permissions to the bot key when separable.
- Live trade scope is prohibited until a promotion package is approved.

## Testnet limitation

Testnet is useful for integration/workflow tests but is not a reliable model of production liquidity, volume, or fill behavior. Execution research must use realistic production market-data/replay/shadow evidence.

## Initial public methods of interest

Examples include instrument definitions, order books, trades, index/volatility information, and server time. Exact method/channel contracts must be versioned from current official docs before implementation.

## Primary references

- https://docs.deribit.com/
- https://support.deribit.com/hc/en-us/articles/38507223482781-API-guidance
- https://support.deribit.com/hc/en-us/articles/28685393662365-Deribit-Testnet
