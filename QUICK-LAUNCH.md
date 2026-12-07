# Quick Launch: from an Idea to a deployed instance

The example builds an app `my_app`.
It also (optionally) bakes a second app into the image (e.g. for dependency apps, like erpnext)
that already is cloned on the on disk.

Finally deploy the result image to a remote node.

## 1. Create new Project / App

```bash
mkdir my_app && cd my_app
copier copy gh:iq-company/devcontainerize . --trust
```

`app_name` has to be a valid Python package name (not `my-app`).
`default_dbms` decides which database client ends up in the image, and the images carry only that one:
pick the database you will actually run.

Copier creates `.venv` and installs the `ops` CLI into it.

## 2. Add an extra app (optional)

In `ops/build/stages.yml`:

```yaml
apps:
  - name: frappe
    source: https://github.com/frappe/frappe
    ref: version-16
  - name: my_app
    source: local            # the checkout itself
    ref: HEAD
  - name: lv_quotator
    source: ../lv_quotator   # a directory next to the checkout
  - name: some_app
    source: https://github.com/org/some_app
    ref: version-16
    auto_install: false      # in the image, but not in every new site
```

Apps with a path source are copied into the build context and mounted live into
the devcontainer.
Paths may differ per dev-machine.
If that's the case, the paths may be adjusted for the workstation in `.env` in the envs:
`IQ_APP_SOURCE_LV_QUOTATOR=../../elsewhere/lv_quotator` (instead of changing `stages.yml`).

## 3. Add the stage you want to deploy

```bash
ops stage add prod -t release
```

This writes the stage and offers to create `ops/env/.env.prod` with fresh
credentials; the database comes from `default_dbms`.

For a remote-node deployment, add the `deploy` block in `ops/build/stages.yml`:

```yaml
stages:
  prod:
    target: release
    env_file: .env.prod
    profiles: [redis, init, stack]   # add 'db' unless you use sqlite
    deploy:
      host: iq@node.example.com
      images: ssh                    # docker save | zstd | ssh | docker load
```

`stage add` also writes `image_suffix: -prod`, which renames the image to `my-app-release-prod`.

That is only needed when the stage overrides the app list; otherwise **drop the line**.

If the node already exposes our **default port: `8010`**, the stack needs to publish on another port:
Uncomment `FRONTEND_PORT` in `ops/env/.env.prod` and change the port

## 4. Build

```bash
ops stage build prod
```

Builds targets: base, builder, dev and release.
`ops stage show prod` lists what will go into the image and flags a path app that has an invalid path.

The image name is the stage's target (`my-app-release`) and gets tagged with `ops/build/VERSION`.
Use `IQ_IMAGE` / `IQ_IMAGE_TAG` in `env/.env.prod` to override it.

The release image is rebuilt when:
- its VERSION tag does not exist
- and the app's own source code has a fit in the `hash_files` list.

-> To release an update, bump `ops/build/VERSION` or build with `--force`.

## 5. Deploy

```bash
ops deploy prod --init --env    # first time: create directories, upload env
ops deploy prod                 # update: maintenance mode, migrate, restart
ops deploy prod --status
ops deploy prod --rollback      # back to the images of the previous deploy
```

The first deploy transfers the images over SSH, which takes a while. Updates
only transfer what changed.

## 6. Check

```bash
ops deploy prod --status
curl -H "Host: my-app.local" http://<node>:8011/api/method/ping
```

Which apps a new site receives is decided by `auto_install` and lands in
`install_apps` in `common_site_config.json`. It takes effect at `bench new-site`
only — existing sites keep what they have, use
`bench --site <site> install-app <app>` there.

## 7. Clean up

```bash
ops deploy prod --down          # remove the stack on the node, keep the data
ops deploy prod --down -v       # ... and delete the volumes (asks first)
```

Without `-v` the volumes survive and `ops deploy prod` brings the instance back with its site and database.
With the `-v` parameter everything is gone.
