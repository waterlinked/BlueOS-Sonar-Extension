"""
Code for integration of Water Linked Sonar 3D-15 with BlueOS
"""

import os
import time
import threading
from typing import List, Optional

from loguru import logger

from blueoshelper import request
from sonarfinder import find_the_sonar, check_for_proper_sonar

HOSTNAME = "192.168.194.96"  # Sonar's mdns fallback address: probed, but rarely reachable

RECHECK_INTERVAL = 5  # seconds between health checks once the sonar is found
LOST_CONTACT_THRESHOLD = 3  # consecutive failed health checks before searching again
HEALTHCHECK_TIMEOUT = 3  # more forgiving than the 1s discovery probe: a busy sonar is not "lost"
MAX_SEARCH_BACKOFF = 30  # cap (seconds) on the growing pause between failed discovery sweeps

# the extension bind-mounts /root/.config, so the last confirmed sonar address
# survives restarts and a warm reboot can skip the slow nmap sweep
CONFIG_DIR = "/root/.config/waterlinked"
LAST_IP_FILE = os.path.join(CONFIG_DIR, "sonar_last_ip")


def load_last_hostname() -> Optional[str]:
    """Return the last confirmed sonar address persisted to disk, or None."""
    try:
        with open(LAST_IP_FILE) as file:
            return file.read().strip() or None
    except OSError:
        return None


def save_last_hostname(ip: str) -> None:
    """Persist the confirmed sonar address so the next start can probe it first."""
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp_path = f"{LAST_IP_FILE}.tmp"
        with open(tmp_path, "w") as file:
            file.write(ip)
        os.replace(tmp_path, LAST_IP_FILE)  # atomic replace
    except OSError as error:
        logger.warning(f"could not persist sonar address: {error}")


# pylint: disable=too-many-instance-attributes
# pylint: disable=unspecified-encoding
# pylint: disable=too-many-branches
# pylint: disable=too-many-statements
class SonarDriver(threading.Thread):
    """
    Simplified driver for detecting the sonar and reporting its status.
    """

    status = "Starting"
    hostname = None  # confirmed sonar address exposed to the UI; None while searching
    enabled = True

    def __init__(self) -> None:
        threading.Thread.__init__(self)
        # daemon so the process can exit (and Docker can restart it) if the main
        # thread ever dies, instead of hanging forever joining this loop.
        self.daemon = True

    def report_status(self, msg: str) -> None:
        """
        Updates the status and logs it.

        Args:
            msg (str): The status message to report.
        """
        self.status = msg
        logger.debug(msg)

    def get_status(self) -> dict:
        """
        Returns the current status as a dictionary.

        Returns:
            dict: A dictionary containing the current status, enabled state, and hostname.
        """
        return {
            "status": self.status,
            "enabled": self.enabled,
            "hostname": self.hostname,
        }

    def wait_for_cable_guy(self) -> None:
        """
        Waits for the Docker cable-guy to come online.
        """
        while not request("http://host.docker.internal/cable-guy/v1.0/ethernet"):
            self.report_status("waiting for cable-guy to come online...")
            time.sleep(1)

    def probe_candidates(self) -> List[str]:
        """
        Addresses to try directly (cheap) before falling back to an nmap sweep:
        the currently-known address, the last one persisted to disk, and the
        well-known fallback. Deduplicated, order preserved.
        """
        candidates: List[str] = []
        for candidate in (self.hostname, load_last_hostname(), HOSTNAME):
            if candidate and candidate not in candidates:
                candidates.append(candidate)
        return candidates

    def adopt_sonar(self, ip: str) -> None:
        """Record a confirmed sonar address, expose it to the UI, and persist it."""
        self.hostname = ip
        save_last_hostname(ip)
        self.report_status(f"Sonar found at {ip}")

    def look_for_sonar(self) -> None:
        """
        Waits for the sonar to show up at a known address or finds it on the network.
        """
        self.wait_for_cable_guy()
        backoff = 1
        while True:
            for candidate in self.probe_candidates():
                self.report_status(f"Trying to talk to sonar at http://{candidate}/api/v1/about")
                # validate identity so we never lock onto a non-sonar device that grabbed
                # the sonar's old DHCP lease (or answers on the fallback address)
                if check_for_proper_sonar(candidate):
                    self.adopt_sonar(candidate)
                    return
            self.report_status("Could not talk to sonar, looking for it in the local network...")
            found_sonar = find_the_sonar()
            if found_sonar:
                self.adopt_sonar(found_sonar)
                return
            # back off between full nmap sweeps so an absent sonar does not peg the
            # Pi with continuous subnet scans; resets to 1s once we start over.
            time.sleep(backoff)
            backoff = min(backoff * 2, MAX_SEARCH_BACKOFF)

    def watch_sonar(self) -> None:
        """
        Periodically checks that the sonar still responds. Returns when contact
        is lost, so that detection can start over (e.g. after the sonar reboots
        onto a different IP address).
        """
        failed_checks = 0
        while self.enabled:
            time.sleep(RECHECK_INTERVAL)
            # a more forgiving timeout than discovery, and validate identity so an
            # impostor on the sonar's reclaimed IP cannot mask a real loss of contact
            if check_for_proper_sonar(self.hostname, timeout=HEALTHCHECK_TIMEOUT):
                failed_checks = 0
                continue
            failed_checks += 1
            if failed_checks >= LOST_CONTACT_THRESHOLD:
                lost = self.hostname
                self.hostname = None  # hide the now-dead iframe while we search again
                self.report_status(f"Lost contact with sonar at {lost}, searching for it again...")
                return

    def run(self) -> None:
        """
        Main loop for detecting the sonar and reporting its status.
        An exception in one detection attempt must not kill the thread,
        so each attempt is wrapped in a try/except and retried.
        """
        while self.enabled:
            try:
                self.look_for_sonar()
                self.report_status("Sonar detection complete. Ready.")
                self.watch_sonar()
            except Exception as error:  # pylint: disable=broad-except
                logger.exception(f"Error in sonar detection: {error}, retrying in 5 seconds")
                # surface the error on /get_status instead of masquerading as normal searching
                self.report_status(f"Sonar detection error, retrying: {error}")
                time.sleep(5)

        logger.error("Driver Quit! This should not happen.")
