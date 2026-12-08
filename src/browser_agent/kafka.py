import json
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

@dataclass
class KafkaConfig:
    bootstrap_servers: str

class KafkaBus:
    def __init__(self, bootstrap_servers: str):
        from confluent_kafka import Producer

        self.bootstrap_servers = bootstrap_servers
        self._producer = Producer({"bootstrap.servers": bootstrap_servers})

    def publish(self, topic: str, key: str, payload: dict) -> None:
        self._producer.produce(
            topic=topic,
            key=key.encode("utf-8"),
            value=json.dumps(payload).encode("utf-8"),
        )
        self._producer.flush()

    def consumer(self, group_id: str, topics: list[str], max_poll_interval_ms: int | None = None):
        from confluent_kafka import Consumer

        config = {
            "bootstrap.servers": self.bootstrap_servers,
            "group.id": group_id,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
        if max_poll_interval_ms:
            config["max.poll.interval.ms"] = int(max_poll_interval_ms)
        c = Consumer(config)
        c.subscribe(topics)
        return c

class NullBus:
    def publish(self, topic: str, key: str, payload: dict) -> None:
        logger.info("null-bus publish", extra={"topic": topic, "key": key, "payload": payload})

    def consumer(self, group_id: str, topics: list[str], max_poll_interval_ms: int | None = None):
        raise RuntimeError("NullBus does not support consuming")

def get_bus(bootstrap_servers: str | None):
    if not bootstrap_servers:
        return NullBus()
    return KafkaBus(bootstrap_servers)
