# Network tests
import os
import random
import re
import subprocess
import json
from threading import Thread
import dns.resolver
import speedtest

PING_INTERVAL = 0.1 # Seconds between pings
DNS_TIMEOUT = 5 # Seconds before a DNS query is treated as failed
DNS_PORTS = range(20000,32768) # Ports to send DNS queries from. Linux doesn't give these to other programs by itself

SITE_DOWN = {"latency":None,"loss":100.0,"jitter":None} # No replies, so there is no latency or jitter to report

# Errors from ping which mean the site can't be reached, as opposed to ping itself not working
UNREACHABLE_ERRORS = ("name resolution","not known","no address associated","unreachable","no route to host")


def parse_ping(stdout,stderr=""): # Turn the output of ping into loss / latency / jitter

    loss = re.search(r"([\d.]+)% packet loss",stdout)

    if not loss:
        if any(error in stderr.lower() for error in UNREACHABLE_ERRORS):
            return dict(SITE_DOWN)
        raise ValueError(f"Unexpected ping output: {(stderr or stdout).strip()}")

    rtt = re.search(r"= [\d.]+/([\d.]+)/[\d.]+/([\d.]+) ms",stdout) # min/avg/max/mdev, missing when nothing replied

    return {
        "latency":float(rtt.group(1)) if rtt else None,
        "loss":float(loss.group(1)),
        "jitter":float(rtt.group(2)) if rtt else None
    }


class NetworkCollector(object): # Main network collection class

    def __init__(self,sites,count,dns_test_site,nameservers_external):
        self.sites = sites # List of sites to ping
        self.count = str(count) # Number of pings
        self.stats = [] # List of stat dicts
        self.dnsstats = [] # List of stat dicts
        self.dns_test_site = dns_test_site # Site used to test DNS response times
        self.nameservers = []
        self.nameservers = nameservers_external
        self.dns_ports = random.sample(DNS_PORTS,len(self.nameservers)) # The port to send from, for each nameserver
        self.ping_timeout = max(60,count * PING_INTERVAL + 30) # Allows for slow name lookups during an outage
        self.max_duration = self.ping_timeout + DNS_TIMEOUT # Longest time one collection can take


    def pingtest(self,count,site):

        try:
            result = subprocess.run(
                ["ping","-n","-i",str(PING_INTERVAL),"-c",str(count),site],
                capture_output=True,
                text=True,
                timeout=self.ping_timeout,
                env={**os.environ,"LC_ALL":"C"}
            )
            netdata = parse_ping(result.stdout,result.stderr)

        except subprocess.TimeoutExpired: # Usually a name lookup that hangs because the connection is down
            netdata = dict(SITE_DOWN)

        except Exception as e: # The test itself is broken, so there is no measurement to report
            print(f"Error pinging {site}: {e}")
            return False

        self.stats.append({"site":site,**netdata})

        return True

    def dnstest(self,site,number):

        # Queries to a nameserver are always sent from the same port. Docker Desktop stops delivering replies to a port
        # that was used once and then not for some minutes, so with a new port each time, more and more queries would fail

        nameserver = self.nameservers[number]
        my_resolver = dns.resolver.Resolver(configure=False)

        server = [] # Resolver needs a list
        server.append(nameserver[1])


        try:

            my_resolver.nameservers = server
            my_resolver.timeout = DNS_TIMEOUT
            my_resolver.lifetime = DNS_TIMEOUT

            answers = my_resolver.resolve(site,'A',source_port=self.dns_ports[number])

            dns_latency = round(answers.response.time * 1000,2)

            dnsdata = {
                "nameserver":nameserver[0],
                "nameserver_ip":nameserver[1],
                "latency":dns_latency
            }

            self.dnsstats.append(dnsdata)

        except Exception as e:
            print(f"Error performing DNS resolution on {nameserver}")
            print(e)

            dnsdata = {
                "nameserver":nameserver[0],
                "nameserver_ip":nameserver[1],
                "latency":5000
            }
            
            self.dnsstats.append(dnsdata)

            # In case it's the port that doesn't work
            self.dns_ports[number] = random.choice([port for port in DNS_PORTS if port not in self.dns_ports])

        return True

    def collect(self):

        # Empty preveious results
        self.stats = []
        self.dnsstats = []

        # Create threads, start them
        threads = []

        for item in self.sites:
            t = Thread(target=self.pingtest, args=(self.count,item,))
            threads.append(t)
            t.start()

        # Wait for threads to complete
        for t in threads:
            t.join()

        # Create threads, start them
        threads = []            

        for number in range(len(self.nameservers)):
            s = Thread(target=self.dnstest, args=(self.dns_test_site,number,))
            threads.append(s)
            s.start()            

        # Wait for threads to complete
        for s in threads:
            s.join()

        results = json.dumps({
            "stats":self.stats,
            "dns_stats":self.dnsstats
        })

        return results


class Netprobe_Speedtest(object): # Speed test class

    def __init__(self):
        self.speedtest_stats = {"download": None, "upload": None}

    def netprobe_speedtest(self):

        s = speedtest.Speedtest()
        s.get_best_server()
        download = s.download()
        upload = s.upload()

        self.speedtest_stats = {
            "download": download,
            "upload": upload
        }

    def collect(self):

        self.speedtest_stats = {"download": None, "upload": None}
        self.netprobe_speedtest()

        results = json.dumps({
            "speed_stats":self.speedtest_stats
        })

        return results
