# Data presentation service (prometheus)

import time
from prometheus_client.core import GaugeMetricFamily, REGISTRY
from prometheus_client import start_http_server
import json
from helpers.redis_helper import *
from helpers.logging_helper import *
from config import Config_Netprobe, Config_Presentation

# Logging config

logger = setup_logging("logs/presentation.log")

def average(values):

    return sum(values) / len(values) if values else None

def summarize_sites(stats): # Aggregate the individual site results into one

    # If only a minority of sites are down then the fault is theirs, not the internet connection's,
    # so leave them out. They are still visible in the individual site metrics.

    down = [item for item in stats if float(item['loss']) >= 100]

    if len(down) * 2 < len(stats):
        stats = [item for item in stats if item not in down]

    return {
        "loss":average([float(item['loss']) for item in stats]),
        "latency":average([float(item['latency']) for item in stats if item['latency'] is not None]),
        "jitter":average([float(item['jitter']) for item in stats if item['jitter'] is not None])
    }

def penalty(value,threshold): # 0 is perfect, 1 is at or beyond the threshold

    if value is None: # Nothing replied, so there was nothing to measure
        return 1

    return min(value / threshold,1)

def health_score(loss,latency,jitter,dns_latency):

    score = (
        1
        - Config_Presentation.weight_loss * penalty(loss,Config_Presentation.threshold_loss)
        - Config_Presentation.weight_latency * penalty(latency,Config_Presentation.threshold_latency)
        - Config_Presentation.weight_jitter * penalty(jitter,Config_Presentation.threshold_jitter)
        - Config_Presentation.weight_dns_latency * penalty(dns_latency,Config_Presentation.threshold_dns_latency)
    )

    return max(0,round(score,6)) # Rounding avoids results like -0.0000000001

class CustomCollector(object):

    def collect(self):

        # Connect to Redis and get the latest results

        try:
            cache = RedisConnect()
            results_netprobe = cache.redis_read('netprobe')
            results_speedtest = cache.redis_read('speedtest')
        except Exception as e:
            logger.error("Could not read from Redis")
            logger.error(e)
            return

        if results_netprobe:
            yield from self.netprobe_metrics(json.loads(json.loads(results_netprobe)))

        if results_speedtest: # Speed test is optional
            yield self.speedtest_metrics(json.loads(json.loads(results_speedtest)))

    def netprobe_metrics(self,stats_netprobe):

        stats = stats_netprobe['stats']
        summary = summarize_sites(stats)

        g = GaugeMetricFamily("Network_Stats", 'Network statistics for latency and loss from the probe to the destination', labels=['type','target'])

        for item in stats: # Expose each individual latency / loss metric for each site tested
            for metric in ('latency','loss','jitter'):
                if item[metric] is not None:
                    g.add_metric([metric,item['site']],float(item[metric]))

        for metric in ('latency','loss','jitter'): # Calculate these in presentation rather than prom to reduce cardinality
            if summary[metric] is not None:
                g.add_metric([metric,'all'],summary[metric])

        yield g

        h = GaugeMetricFamily("DNS_Stats", 'DNS performance statistics for various DNS servers', labels=['server'])

        my_dns_latency = None

        for item in stats_netprobe['dns_stats']:
            h.add_metric([item['nameserver']],item['latency'])

            if item['nameserver'] == Config_Netprobe.DNS_NAMESERVER_4:
                my_dns_latency = float(item['latency']) # Grab the current DNS latency of the probe's DNS resolver

        yield h

        if not stats: # Every ping test failed to run, so there is nothing to base a score on
            return

        i = GaugeMetricFamily("Health_Stats", 'Overall internet health function')
        i.add_metric([],health_score(summary['loss'],summary['latency'],summary['jitter'],my_dns_latency))

        yield i

    def speedtest_metrics(self,stats_speedtest):

        s = GaugeMetricFamily("Speed_Stats", 'Speedtest performance statistics from speedtest.net', labels=['direction'])

        for direction,speed in stats_speedtest['speed_stats'].items():
            if speed:
                s.add_metric([direction],speed)

        return s


if __name__ == '__main__':

    start_http_server(Config_Presentation.presentation_port,addr=Config_Presentation.presentation_interface)
    
    REGISTRY.register(CustomCollector())
    while True:
        time.sleep(15)