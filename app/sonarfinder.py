import json
import time
from typing import List, Optional

import nmap3
from loguru import logger

from blueoshelper import request

MAX_NMAP_ATTEMPTS = 10


def check_for_proper_sonar(ip: str, timeout: int = 1, attempts: int = 1) -> bool:
    """
    Check the /api/v1/about endpoint for the product_name field.

    Distinguishes "could not reach it" (worth retrying) from "reached it but it is
    the wrong product" (reject immediately), so a slow-but-present sonar is not
    misclassified as absent, and a non-sonar device is never adopted.

    Args:
        ip (str): The IP address of the sonar
        timeout (int): Per-probe socket deadline in seconds
        attempts (int): How many times to retry an unreachable host before giving up
    Returns:
        bool: True if a Water Linked Sonar 3D-15 answered, False otherwise
    """
    url = f"http://{ip}/api/v1/about"
    for _ in range(attempts):
        response = request(url, timeout=timeout)
        if response is None:
            continue  # unreachable / timed out -> retry rather than reject
        try:
            return "Sonar 3D-15" in json.loads(response)["product_name"]
        except Exception as e:
            logger.debug(f"{ip} responded but is not a sonar: {e}")
            return False
    return False


def get_ips_wildcards(ips: List[str]) -> List[str]:
    """
    Takes a list of ip strings and replaces the last field with * for it to be used by nmap

    Args:
        ips (List[str]): List of IP addresses in string format
    Returns:
        List[str]: List of IP addresses with the last field replaced by *
    """
    return [".".join([*(ip.split(".")[0:-1]), "*"]) for ip in ips]


def find_the_sonar() -> Optional[str]:
    """
    The sonar always reports its fallback address (192.168.194.96) on mdns,
    not its actual DHCP address, so mdns cannot be used for discovery.
    Nmap to the rescue!

    Returns the IP address of the sonar if found, None otherwise.
    """

    nmap = nmap3.Nmap()
    # generate the scan mask from our current ips
    # cable-guy can be temporarily unavailable (e.g. under load), in which case
    # we skip this scan instead of crashing the detection thread
    response = request("http://host.docker.internal/cable-guy/v1.0/ethernet")
    if response is None:
        logger.warning("cable-guy did not respond, skipping this scan")
        return None
    try:
        networks = json.loads(response)
    except json.JSONDecodeError as e:
        logger.warning(f"could not parse cable-guy response: {e}")
        return None
    # each network's "addresses" looks like [{'ip': '192.168.2.2', 'mode': 'server'}]
    # guard against a cable-guy schema change so a shape mismatch skips this scan
    # instead of throwing into the detection thread
    try:
        current_ips = []
        for network in networks:
            for entry in network["addresses"]:
                current_ips.append(entry["ip"])
    except (KeyError, TypeError) as e:
        logger.warning(f"unexpected cable-guy response shape, skipping this scan: {e}")
        return None

    scans = get_ips_wildcards(current_ips)
    logger.info(f"Scanning: {scans} for Sonars")
    candidates = []
    for ip in scans:
        results: list = []
        attempts = 0
        while not results and attempts < MAX_NMAP_ATTEMPTS:
            try:
                # -n: skip reverse-DNS (there is no DNS on the ROV subnet, so it only
                #     stalls the scan). --host-timeout: bound time spent on down hosts
                #     (an all-down /24 otherwise takes ~100s); a live sonar answers in ms.
                results = nmap.scan_top_ports(ip, args="-n --host-timeout 10s -p 80 --open")
            except (
                nmap3.exceptions.NmapExecutionError,
                nmap3.exceptions.NmapXMLParserError,
                ValueError,
            ) as e:
                attempts += 1
                logger.debug(f"error running nmap: {e}, trying again in 1 second")
                time.sleep(1)
        if not results and attempts >= MAX_NMAP_ATTEMPTS:
            logger.warning(f"nmap failed {MAX_NMAP_ATTEMPTS} times on {ip}, skipping this subnet")
        for result in results:
            if result in current_ips:
                continue
            if result in ("runtime", "stats"):
                continue
            candidates.append(result)

    logger.info(f"candidates for being a sonar: {candidates}")

    for candidate in candidates:
        # a candidate that already answered port 80 deserves patience: it may be a
        # sonar still booting its HTTP API, so allow a longer timeout and a retry.
        if check_for_proper_sonar(candidate, timeout=3, attempts=2):
            return candidate
        logger.debug(f"{candidate} is not a sonar")
    logger.warning("No sonar found")
    return None
