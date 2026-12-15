# W12 · Push Notification Payload Parser

> Implemented type-safe APNs rich media attachment decoder with graceful fallback for malformed payloads.

## Supported Attachment Schemas

| Payload Key | Type | Fallback Behavior | Test Coverage |
| :--- | :--- | :--- | :--- |
| `aps.alert` | `String \| Dictionary` | Falls back to localized title | `100%` |
| `media.url` | `HTTPS URL` | Drops untrusted non-HTTPS schemes | `100%` |
| `thread_id` | `UUID` | Groups under `starlight.default` | `100%` |

## Swift Decoder Snippet

```swift
struct RichPushPayload: Decodable, Sendable {
    let alertTitle: String
    let alertBody: String
    let mediaURL: URL?
    let threadID: String
}
```

## Verification

- [x] XCTest fixture suite (18 edge-case payloads) passed in `0.42s`
- [x] Zero force-unwraps or unguarded `try!` calls in decoder module
