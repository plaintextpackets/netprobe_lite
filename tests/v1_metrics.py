"""How v1.4.4 worked out its metrics and score, copied from its presentation.py with its default settings.

Only for test_metrics.py, which checks that v2 gives the same numbers. Don't improve this file.
"""
from prometheus_client.core import GaugeMetricFamily


class Config_Presentation:
    weight_loss, weight_latency, weight_jitter, weight_dns_latency = .6, .15, .2, .05
    threshold_loss, threshold_latency, threshold_jitter, threshold_dns_latency = 5, 100, 30, 100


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

def netprobe_metrics(stats_netprobe):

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

        if item['nameserver'] == "My_DNS_Server":
            my_dns_latency = float(item['latency']) # Grab the current DNS latency of the probe's DNS resolver

    yield h

    if not stats: # Every ping test failed to run, so there is nothing to base a score on
        return

    i = GaugeMetricFamily("Health_Stats", 'Overall internet health function')
    i.add_metric([],health_score(summary['loss'],summary['latency'],summary['jitter'],my_dns_latency))

    yield i
