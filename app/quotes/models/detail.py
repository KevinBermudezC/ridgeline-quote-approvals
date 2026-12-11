from app.process.models.evaluation import Evaluation

from .decision_record import DecisionRecord
from .summary import QuoteSummary


class QuoteDetail(QuoteSummary, Evaluation):
    decisions: list[DecisionRecord]
