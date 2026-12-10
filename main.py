"""Night Watch executable entry point."""
from night_watch.night import Night
from night_watch.rules import compile_ruleset, eval_cond, infer_fact_refs, parse_condition, parse_outcome
from night_watch.service import ENGINE, Engine, Handler, main
from night_watch.validation import validate_event

__all__ = [
    "ENGINE", "Engine", "Handler", "Night", "compile_ruleset", "eval_cond",
    "infer_fact_refs", "main", "parse_condition", "parse_outcome", "validate_event",
]

if __name__ == "__main__":
    main()
