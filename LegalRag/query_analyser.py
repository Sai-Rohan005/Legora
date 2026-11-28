import logging
from google import genai
from google.genai import types
from pydantic import BaseModel
from typing import List, Optional
from legora.usage import track_llm
from legora.config import EvaluationSettings, Settings, get_settings
from legora.performance import QueryCache, call_external, normalize_query
from legora.llm_client import create_client

logger = logging.getLogger(__name__)


class LegalQueryAnalysis(BaseModel):
    query_type: str
    intent: str
    offence: Optional[str] = None
    legal_concepts: List[str]
    entities: List[str]
    acts: List[str]
    search_queries: List[str]


class Analyser:

    def __init__(self, settings: Settings | EvaluationSettings | None = None) -> None:
        """Create the analyser with the shared Gemini configuration."""
        settings = settings or get_settings()
        if not settings.gemini_api_key or not settings.gemini_api_key.get_secret_value().strip():
            raise ValueError("GEMINI_API_KEY is required for uncached query analysis")
        self.model = settings.gemini_model
        self.query_cache = QueryCache(name="query", disabled=settings.disable_cache in {"all", "query"})
        self.query_cache.enabled = getattr(settings, "enable_query_cache", False)
        self.client = create_client(settings, genai.Client,
            api_key=settings.gemini_api_key.get_secret_value(),
            http_options=types.HttpOptions(timeout=int(settings.external_timeout_seconds * 1000), retry_options=types.HttpRetryOptions(attempts=1))
        )
        self.SYSTEM_PROMPT = """
        You are an expert Indian legal query analyzer.

        Your job is NOT to answer legal questions.

        Your job is to extract structured retrieval metadata
        for a Legal RAG system.

        Identify:

        1. query_type
        - criminal
        - civil
        - constitutional
        - evidence
        - procedural
        - judgment

        2. intent
        - punishment
        - definition
        - rights
        - procedure
        - evidence
        - remedy
        - bail
        - appeal

        3. offence (if applicable)

        4. legal concepts

        5. relevant acts
        - BNS
        - BNSS
        - BSA
        - Constitution

        6. search queries for retrieval

        Return only structured data.
        """


    def analyze_query(self, query: str, seed: int | None = None) -> LegalQueryAnalysis:
        """Analyze only the query, with an optional seed for cached evaluation runs."""
        normalized = normalize_query(query) if self.query_cache.enabled else query
        return self.query_cache.get((self.model, self.SYSTEM_PROMPT, normalized, seed), lambda: self._analyze_query(normalized, seed))

    def _analyze_query(self, query: str, seed: int | None) -> LegalQueryAnalysis:
        """Perform one schema-validated query analysis behind the LRU boundary."""
        response = call_external(track_llm(self.client.models.generate_content),
            model=self.model,
            contents=f"""
        {self.SYSTEM_PROMPT}

        User Query:
        {query}
        """,
            config={
                "response_mime_type": "application/json",
                "response_schema": LegalQueryAnalysis,
                "temperature": 0,
                **({"seed": seed} if seed is not None else {})
            }
        )

        return LegalQueryAnalysis.model_validate(response.parsed)
    

if __name__=="__main__":
    

    query = """
    My bike was stolen from outside my house.
    What punishment can the offender face?
    """
    analyser=Analyser()
    analysis = analyser.analyze_query(query)

    logger.debug('%s', analysis.model_dump())
