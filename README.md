# Netprobe

Netprobe measures the quality of your internet connection at home, all day long. It tells you whether your internet is OK, where the problem is if it isn't, and gives you a report that you can show your provider.

![The Netprobe dashboard with example data](docs/images/dashboard.png)

- **A score from 0 to 100%**, from packet loss, latency, jitter and DNS
- **Every outage of 10 seconds or more**, with its likely cause: your home network, your provider, DNS or the sites
- **What your connection is good enough for**, such as video calls and online gaming
- **A report of the last 30 days** to print or save as a PDF

> **v2 is in beta.** To try it, follow [Try the beta](docs/upgrade-to-v2.md#try-the-beta). The steps below are for v2 once it's released. For the current version, v1, see [its README](https://github.com/plaintextpackets/netprobe_lite/tree/master#readme).

## Install

You need a computer that is always on, with a recent version of [Docker](https://docs.docker.com/get-started/get-docker/). An old PC or a Raspberry Pi will do. Connect it to your router with a cable, as problems with Wi-Fi would otherwise look like problems with your internet.

**Do you already use v1?** Follow [Upgrading from v1 to v2](docs/upgrade-to-v2.md) instead. Your history and settings are kept.

1. Make a new folder, for example `netprobe`.

2. Save [compose.yml](https://raw.githubusercontent.com/plaintextpackets/netprobe_lite/main/compose.yml) in it. This is the only file you need.

3. Open a terminal in that folder and start Netprobe:

   ```
   docker compose up -d
   ```

4. Open `http://x.x.x.x:3001/d/app/netprobe`, where `x.x.x.x` is the address of that computer. On the computer itself, use `localhost`.

5. Log in with the user name `admin` and the password `admin`, and choose your own password.

The first results are there after about half a minute. Netprobe starts again by itself after a restart of the computer, as long as Docker does.

## Set it up for your home

Netprobe works without any settings, but these two are worth adding. Save this as `config.yml` in the same folder, with your own addresses:

```yaml
# Your router's address, to tell problems at home from problems with your provider
router: 192.168.1.1

# The DNS server you use at home, often your router too
dns:
  my_server:
    address: 192.168.1.1
```

Then restart Netprobe:

```
docker compose restart netprobe
```

[config.example.yml](config.example.yml) explains all settings, such as the sites that are pinged, the DNS servers and how the score is worked out. If there is a mistake in your file, `docker compose logs netprobe` says what to fix.

## Update

In the folder with your `compose.yml`:

```
docker compose pull
docker compose up -d
```

Your history and settings are kept. The [changelog](CHANGELOG.md) says what is new.

## The report for your provider

Click **Report for your provider** at the top of the dashboard. It shows the uptime, the outages by likely cause and the worst hours of the last 30 days. To print it or save it as a PDF, scroll to the end first, so that everything is loaded.

Set your router's address before you rely on it. Without it, Netprobe can't tell whether an outage was your provider's or your own.

## Change more

These are changes in `compose.yml`. Run `docker compose up -d` afterwards.

- **Another port:** change the first number in `"3001:3000"`
- **Keep the history longer or shorter:** change `1y` in `--storage.tsdb.retention.time=1y`. Older history is deleted
- **Don't start by itself:** change `restart: always` to `restart: "no"`, in all three places
- **Store the data in your own folders:** see [Data in your own folders](docs/upgrade-to-v2.md#data-in-your-own-folders)
- **Use your own Grafana:** see [Your own Grafana](docs/upgrade-to-v2.md#your-own-grafana)

## Questions

**How is the score worked out?**
It starts at 100%. Packet loss takes off up to 60%, jitter 20%, latency 15% and slow DNS 5%. You can change this in `config.yml`.

**One of the sites is down. Does that lower my score?**
Not if fewer than half of your sites are down, as the fault is then most likely theirs. If half or more are down, it counts as an outage.

**It says that ping is blocked. What does that mean?**
The sites can be reached, but don't answer pings. Your router, firewall or VPN may be blocking them. Without pings there is no score.

**One of my sites never answers pings.**
Some sites don't answer them at all, such as amazon.com. Choose another one in `config.yml`.

**Why is there no speed test?**
On Windows and Mac, Docker can limit the speed that a container reaches to a fraction of the real one, so the results would be misleading. Use a speed test in your browser.

**Pi-hole or another DNS server runs on the same computer, and Netprobe can't reach it.**
Use the address of Docker's gateway instead. This command shows it:

```
docker inspect netprobe-probe --format "{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}"
```

**I forgot my password.**
This sets a new one:

```
docker compose exec grafana grafana cli admin reset-admin-password NEW_PASSWORD
```

**How do I remove everything?**
This also deletes your history and can't be undone:

```
docker compose down -v
```

**Something else is wrong.**
`docker compose logs netprobe` usually says what. If it doesn't help, [open an issue](https://github.com/plaintextpackets/netprobe_lite/issues).

## Video

This [tutorial on YouTube](https://youtu.be/Wn31husi6tc) shows how to install and use Netprobe. It was made for v1, so the installation and the dashboard look different now.

## Support the project

If you like Netprobe, you can [buy me a coffee](https://buymeacoffee.com/plaintextpm).

## License

Netprobe is released under the [PolyForm Noncommercial License 1.0.0](LICENSE). You are free to use, modify and share it for non-commercial purposes, such as monitoring your own home internet connection.

Commercial use needs permission first. To ask for it, or if you have any questions, please contact [plaintextpackets@gmail.com](mailto:plaintextpackets@gmail.com).

Contributions are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md).
