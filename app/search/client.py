from urllib.parse import urlparse

from ddgs import DDGS

from app.search.schemas import SearchResult


class DDGSSearchClient:

    def __init__(
        self,
        *,
        timeout: int = 10,
        max_results: int = 5,
    ) -> None:
        self.timeout = timeout
        self.max_results = max_results


    def search(
        self,
        query: str,
    ) -> list[SearchResult]:

        clean_query = query.strip()

        if not clean_query:
            raise ValueError(
                "搜索关键词不能为空"
            )

        raw_results = DDGS(
            timeout=self.timeout
        ).text(
            clean_query,
            max_results=self.max_results,
        )

        results: list[SearchResult] = []
        for item in raw_results:
            url = str(item.get("href") or "").strip()
            parsed = urlparse(url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                continue
            results.append(
                SearchResult(
                    title=str(item.get("title") or ""),
                    url=url,
                    snippet=str(item.get("body") or ""),
                    source_domain=self._get_domain(url),
                )
            )
        return results


    @staticmethod
    def _get_domain(
        url: str,
    ) -> str:

        return urlparse(
            url
        ).netloc
