import httpx


class ToolServerHTTPError(RuntimeError):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


def post(
    url: str,
    path: str,
    files: dict[str, tuple[str, bytes, str]],
    data: dict[str, str],
    token: str,
    timeout: float,
) -> httpx.Response:
    base = httpx.URL(url)
    endpoint = base.copy_with(path=base.path.rstrip("/") + path)
    display_url = endpoint.copy_with(
        username=None, password=None, query=None, fragment=None
    )
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = httpx.post(
            endpoint, files=files, data=data, headers=headers, timeout=timeout
        )
    except httpx.RequestError as exc:
        # Transport messages and response bodies may contain credentials.
        raise RuntimeError(
            f"tool server {display_url} failed: {type(exc).__name__}"
        ) from None
    if not response.is_success:
        raise ToolServerHTTPError(
            f"tool server {display_url} failed: {response.status_code}",
            response.status_code,
        )
    return response
