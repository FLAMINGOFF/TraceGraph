"""Opt-in local OpenTelemetry counters. No paths, identifiers, prompts or query parameters."""
from contextlib import contextmanager
from pathlib import Path
import os
import time


class Measurements:
    def __init__(self, directory):
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import InMemoryMetricReader
        from opentelemetry.sdk.resources import Resource
        self.folder=Path(directory)
        if self.folder.is_symlink() or not self.folder.is_dir():
            raise ValueError("INVALID_METRICS_DIRECTORY")
        self.reader=InMemoryMetricReader()
        self.provider=MeterProvider(resource=Resource({"service.name":"tracegraph"}),
                                    metric_readers=[self.reader],shutdown_on_exit=False)
        meter=self.provider.get_meter("tracegraph")
        self.count=meter.create_counter("tracegraph.requests")
        self.latency=meter.create_histogram("tracegraph.duration",unit="ms")

    @contextmanager
    def span(self, operation):
        start=time.perf_counter()
        attrs={"operation":operation,"result":"error"}
        try:
            yield
            attrs["result"]="ok"
        finally:
            self.count.add(1,attrs)
            self.latency.record((time.perf_counter()-start)*1000,attrs)

    def close(self):
        try:
            records=self.reader.get_metrics_data()
            if records is not None:
                name=f"metrics-{time.time_ns()}-{os.getpid()}.json"
                with (self.folder/name).open("x",encoding="utf8") as out:
                    out.write(records.to_json())
        finally:
            self.provider.shutdown()
