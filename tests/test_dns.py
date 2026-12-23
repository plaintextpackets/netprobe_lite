from types import SimpleNamespace

import dns.resolver
import pytest

from helpers.network_helper import NetworkCollector

NAMESERVERS = [("Google_DNS", "8.8.8.8"), ("Quad9_DNS", "9.9.9.9"), ("My_DNS_Server", "8.8.8.8")]


class Network:
    """Stands in for the DNS library. Notes which port each query is sent from."""

    def __init__(self):
        self.collector = NetworkCollector([], 50, "example.com", NAMESERVERS)
        self.down = set() # Addresses that don't answer
        self.ports = []

    def resolve(self, resolver, site, kind, source_port=0):
        [address] = resolver.nameservers
        self.ports.append((address, source_port))
        if address in self.down:
            raise dns.resolver.LifetimeTimeout(timeout=5, errors=[])
        return SimpleNamespace(response=SimpleNamespace(time=0.02))

    def collect(self):
        """The ports that each address was asked from, and the latencies by name."""
        self.ports = []
        self.collector.collect()
        return sorted(self.ports), {result["nameserver"]: result["latency"] for result in self.collector.dnsstats}


@pytest.fixture
def network(monkeypatch):
    network = Network()
    monkeypatch.setattr(dns.resolver.Resolver, "resolve", lambda *args, **options: network.resolve(*args, **options))
    return network


def test_each_nameserver_keeps_its_own_port(network):
    ports, latencies = network.collect()
    assert len(set(ports)) == 3 and all(port for _, port in ports)
    assert latencies == {"Google_DNS": 20, "Quad9_DNS": 20, "My_DNS_Server": 20}
    for _ in range(5):
        assert network.collect()[0] == ports


def test_failed_query_changes_only_its_own_port(network):
    before, _ = network.collect()
    network.down = {"9.9.9.9"}
    failed, latencies = network.collect()
    assert failed == before # The one that failed is replaced for the next query
    assert latencies == {"Google_DNS": 20, "Quad9_DNS": 5000, "My_DNS_Server": 20}
    network.down = set()
    after, _ = network.collect()
    assert after[:2] == before[:2] and after[2] != before[2]
    assert network.collect()[0] == after
