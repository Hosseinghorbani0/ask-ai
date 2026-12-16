from ask_ai import Observability, OpenAI


def print_event(event):
    metadata = event["metadata"]
    print(
        f"{metadata.provider}/{metadata.model} "
        f"{metadata.latency_ms:.0f}ms cost={metadata.estimated_cost}"
    )


ai = OpenAI().use(
    Observability(
        on_event=print_event,
        # Supply your own pricing map to enable cost estimates.
    )
)
print(ai.ask("Explain observability in one sentence").text)
