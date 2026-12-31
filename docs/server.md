# Run Syncslop on a Linux server

A server can do two separate jobs. Install one or both.

| Mode | What it does | What it does not do |
| --- | --- | --- |
| **Bridge** | Passes changes between one laptop and one phone that use the private server and its SFTP queue. It holds waiting files until the other device returns. | It does not keep a history. Standalone Syncslop devices cannot use it to reach each other. |
| **Vault** | Keeps every captured version from standalone Syncslop devices that you allow. | It does not forward files to another device or serve older laptop and phone workers. |

A sender's own bridge copy also stays on the sender. It is not a server relay.

## Before you start

You need Linux with systemd, Python 3.11 or newer, root access, and a private
address that your devices reach, such as a VPN or LAN address.

1. Download `syncslop-server.zip` from the
   [latest release](https://github.com/eldiegoveliz/syncslop/releases/latest)
   and extract it into an empty folder.
2. Get the server verification key, `docs/server-release-key.json`, from the
   source you trust. It is not `worker/release_key.json`, which only verifies
   laptop and phone workers. An existing installation keeps its own copy. The key
   is not in the ZIP, because a package must not vouch for itself.

## Move an older bridge server

Do not uninstall the older server or start with an empty one. Its state holds
information that the devices do not send again:

- changes the server already learned about but has not delivered;
- phone files that are only waiting on the server;
- the record of which deletions were already applied. Without it, old deleted
  files can come back;
- the pairing of each device, conflicts, and review decisions.

First check. This changes nothing:

```sh
python3 -B installer.py migrate --check \
  --laptop-address LAPTOP_ADDRESS --phone-address PHONE_ADDRESS
```

Then move, as root:

```sh
python3 -B installer.py migrate --system --public-key /path/to/server-release-key.json \
  --laptop-address LAPTOP_ADDRESS --phone-address PHONE_ADDRESS
```

The queue, work folder, and pairing stay where they are. The move waits for no
sync to be running, stops the older services, makes and checks a full backup,
then starts the signed release with the same settings. If anything fails, the
older services start again. An option it does not know stops the move.

Check a small file in both directions, a deletion, and a restart. The older
program files stay in place. To return to them with the current state:

```sh
syncslop rollback --to-legacy
```

Restore the backup by hand only if the state itself is damaged. It is older than
the current state, so changes made after it would be lost.

## Install a new server

Bridge needs an existing restricted SFTP account; see
[coordinator setup](setup.md#prepare-the-network-and-sftp-account).

```sh
# Bridge
python3 -B installer.py install --headless --bridge --public-key server-release-key.json \
  --listen SERVER_ADDRESS --laptop-address LAPTOP_ADDRESS --phone-address PHONE_ADDRESS \
  --queue /srv/syncslop-sftp/queue --sftp-user syncslop-sftp

# Vault
python3 -B installer.py install --headless --vault --public-key server-release-key.json \
  --vault-address SERVER_ADDRESS --vault-port 8471
```

Use both sets of options for both modes. You can add Vault to a Bridge later.
The archives use `/var/lib/syncslop-vault`; choose another empty folder with
`--vault-dir`. Bridge and Vault never share a folder.

## Connect a device

```sh
syncslop connect vault
syncslop connect laptop
syncslop connect phone
```

The command shows one private code and waits until the device really connects.

- For a vault, open **Devices → Join a device** in Syncslop and paste the code.
  Then edit a folder there and choose the server as its backup destination.
- For the bridge, enter the address and code under **Devices → Private server**.
  You can also open the server's address in a browser and choose **Pair a new
  device**. A new device also needs its SSH key on the SFTP account.

A device that already works stays paired. `--replace` creates a new code for a
laptop or phone that you are setting up again.

## Git repositories

The server ignores `.git` paths that devices report, so older workers need no
update for this. See [Git repositories](setup.md#git-repositories).

## Look after the server

| Command | Result |
| --- | --- |
| `syncslop status` | What runs, what waits, and the last contact with each device |
| `syncslop doctor --live` | Checks services, databases, storage, and pairing |
| `syncslop update` | Installs the newest signed release; returns to the previous one if it fails |
| `syncslop update --retry` | Tries a release that failed before |
| `syncslop rollback` | Returns to the previous signed release |
| `syncslop uninstall` | Removes the services. Queue, pairing, keys, and archives stay |

Signed updates also run every six hours. Add `--no-timer` while installing to
turn that off.

If storage is not mounted, or part of the saved state is missing, the server
stops with an explanation. It does not start again from empty folders. One queue
belongs to one work folder, and only one scheduler can use it.
