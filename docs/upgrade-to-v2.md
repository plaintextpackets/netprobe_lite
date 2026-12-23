# Upgrading from v1 to v2

Your history, your Grafana login, your own dashboards and the settings in `.env` are kept. It takes a few minutes, and you can [go back](#going-back-to-v1).

v2 needs only one file, `compose.yml`, as the code is now inside the Docker image. It runs three containers instead of six.

## Try the beta

v2 isn't finished. Follow the steps below, with two differences:

- In step 3, download the [compose.yml of the beta](https://raw.githubusercontent.com/plaintextpackets/netprobe_lite/v2.0.0-beta.1/compose.yml)
- In step 4, also change the line `image: plaintextpackets/netprobe:2` to `image: plaintextpackets/netprobe:2.0.0-beta.1`

You don't get newer versions by yourself. Enter the new version in the same line when there is one, or `2` once v2 is released.

You can also try it without v1, in an empty folder on another computer.

## Before you start

**Have you changed `compose.yml`?** Then you need to make the same changes in the new file, in step 4:

| You changed | In the new file |
|---|---|
| Nothing | Nothing to do |
| The port | The same line, under `grafana` |
| How long the history is kept | v2 keeps a year. **If you keep more than that, change `1y` before you start v2**, or the older history is deleted |
| Where the data is stored | See [Data in your own folders](#data-in-your-own-folders) |
| Removed Grafana | See [Your own Grafana](#your-own-grafana) |
| `restart` | The same lines |

**Never add `-v` to `docker compose down`.** That deletes your history and your login.

## Upgrade

Do this in your `netprobe_lite` folder.

1. Stop v1:

   ```
   docker compose down
   ```

2. Keep the old file, in case you want to go back:

   ```
   mv compose.yml compose.v1.yml
   ```

3. Download the new [compose.yml](https://raw.githubusercontent.com/plaintextpackets/netprobe_lite/main/compose.yml) into the same folder.

4. Make your own changes in it, if you had any.

5. Start v2:

   ```
   docker compose pull
   docker compose up -d --remove-orphans
   ```

Netprobe is at the same address as before, with the same user name and password. The first results are there after about half a minute.

`--remove-orphans` removes the containers that v2 no longer uses, in case v1 wasn't stopped first. Otherwise they keep running, and so does v1's speed test if you had it on.

## After the upgrade

- To update from now on, run `docker compose pull` and `docker compose up -d`. You don't need `git pull` any more
- Your `.env` keeps working. For new settings, such as your router's address, use a `config.yml` instead. Once there is one, `.env` is ignored, so copy your own values to it. [config.example.yml](../config.example.yml) explains every setting
- The graphs continue with your history from v1. The list of outages and the uptime in the provider report start with v2
- v2 has no speed test. On Windows and Mac, Docker can limit the speed that a container reaches to a fraction of the real one, so the results were misleading. Use a speed test in your browser instead. Old results are kept, but the dashboard no longer shows them

## Data in your own folders

If you stored the data in your own folders instead of Docker volumes, make these changes in the new `compose.yml`, with your own folders and user:

```yaml
  prometheus:
    ...
    user: "1000"
    volumes:
      - settings:/etc/netprobe:ro
      - ./data/prometheus:/prometheus

  grafana:
    ...
    user: "1000"
    volumes:
      - settings:/etc/netprobe:ro
      - ./data/grafana:/var/lib/grafana
```

At the end of the file, remove only `prometheus_data:` and `grafana_data:`. Keep `data:` and `settings:`, which v2 needs.

## Your own Grafana

1. In the new `compose.yml`, remove the `grafana` section and `grafana_data:` at the end. Add your port to `prometheus`, as before:

   ```yaml
     prometheus:
       ...
       ports:
         - "XXXX:9090"
   ```

2. Follow the steps above. Your data source and your existing dashboards keep working, as all names are the same.

3. To get the new dashboards, copy them from the container and import both files in Grafana. If it says that a dashboard already exists, that is the one from v1, which you can overwrite:

   ```
   docker cp netprobe-probe:/app/netprobe/stack_files/grafana/dashboards .
   ```

They use your default Prometheus data source. If you have several and the pages stay empty, add `?var-datasource=` and the data source's name to the address, such as `/d/app/netprobe?var-datasource=Netprobe`.

## If something is wrong

**It doesn't start, or there are no results.** Run `docker compose logs netprobe`. It says which settings are used and what is wrong with them.

**The history is gone and the password is admin again.** Don't delete anything, the data is most likely still there under another name. Run `docker volume ls` and look for two names that end in `_prometheus_data` and `_grafana_data`. Installs from before v1.2.1 used the name of the folder, such as `netprobe_lite_grafana_data`. Run `docker compose down`, change `name: netprobe` at the top of `compose.yml` to the part before `_grafana_data`, such as `name: netprobe_lite`, and start again.

**My own DNS server fails since the upgrade.** If you entered the address of Docker's gateway in `.env`, as for Pi-hole on the same computer, that address may have changed. Find the new one with `docker inspect netprobe-probe` and enter it.

## Going back to v1

Your history and login are kept again, including what v2 measured.

**v1 keeps 30 days of history and deletes the rest.** To keep more, change `30d` in `compose.v1.yml` first.

```
docker compose down
mv compose.yml compose.v2.yml
mv compose.v1.yml compose.yml
docker compose pull
docker compose up -d --remove-orphans
```
