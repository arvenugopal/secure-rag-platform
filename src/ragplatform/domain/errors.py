"""Domain errors mapped to HTTP problems by the API layer."""


class RagError(Exception):
    status_code = 400
    code = "bad_request"


class AuthenticationError(RagError):
    status_code = 401
    code = "unauthenticated"


class PermissionDenied(RagError):
    status_code = 403
    code = "forbidden"


class NotFound(RagError):
    status_code = 404
    code = "not_found"


class PayloadTooLarge(RagError):
    status_code = 413
    code = "payload_too_large"


class UnsupportedMedia(RagError):
    status_code = 415
    code = "unsupported_media_type"


class RateLimited(RagError):
    status_code = 429
    code = "rate_limited"


class BudgetExceeded(RagError):
    status_code = 429
    code = "token_budget_exceeded"


class GuardrailBlocked(RagError):
    status_code = 422
    code = "guardrail_blocked"


class ProviderUnavailable(RagError):
    status_code = 503
    code = "model_unavailable"
