"""Route real worker-side SSH connections without changing remote SCP addresses.

Docker fixtures discover reachable endpoints and export them for CLI children.
Run CLI tests through this module so they use the same routing as pytest. Logical
container hostnames remain in task definitions for direct SCP and multi-host SSH;
the framework itself and container-side commands are not patched.
"""

import json
import os
import runpy
import sys
from functools import wraps

from paramiko import SSHClient

ROUTES_ENV = "OTF_TEST_SSH_ROUTES"


def routed_connect(connect, routes):
    """Keep logical container names in tasks and route only their default SSH port."""

    @wraps(connect)
    def connect_to_endpoint(client, hostname, port=22, *args, **kwargs):
        if port == 22 and hostname in routes:
            hostname, port = routes[hostname]
        return connect(client, hostname, port, *args, **kwargs)

    return connect_to_endpoint


if __name__ == "__main__":
    routes = json.loads(os.environ.get(ROUTES_ENV, "{}"))
    SSHClient.connect = routed_connect(SSHClient.connect, routes)
    sys.argv = sys.argv[1:]
    runpy.run_path(sys.argv[0], run_name="__main__")
