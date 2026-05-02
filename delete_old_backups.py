#!/usr/bin/env python3
"""
Delete CloudNative PostgreSQL backups older than a specified number of days.

This script connects to a Kubernetes cluster and removes Backup CRDs that:
1. Have status.phase == "completed"
2. Have a status.stoppedAt timestamp older than the specified threshold

Supports both in-cluster and local kubeconfig authentication.
"""

import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Optional

from kubernetes import config, client
from kubernetes.client.rest import ApiException

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# CloudNative PostgreSQL Backup CRD details
BACKUP_GROUP = "postgresql.cnpg.io"
BACKUP_VERSION = "v1"
BACKUP_PLURAL = "backups"


def load_kubernetes_config() -> None:
    """Load Kubernetes configuration from in-cluster or local kubeconfig."""
    try:
        config.load_incluster_config()
        logger.info("Loaded in-cluster Kubernetes configuration")
    except config.config_exception.ConfigException:
        try:
            config.load_kube_config()
            logger.info("Loaded local Kubernetes configuration from kubeconfig")
        except config.config_exception.ConfigException:
            logger.error("Failed to load Kubernetes configuration")
            sys.exit(1)


def get_all_namespaces(v1_api: client.CoreV1Api) -> List[str]:
    """Get list of all namespaces in the cluster."""
    try:
        namespaces = v1_api.list_namespace()
        namespace_names = [ns.metadata.name for ns in namespaces.items]
        logger.info(f"Found {len(namespace_names)} namespaces")
        return namespace_names
    except ApiException as e:
        logger.error(f"Failed to list namespaces: {e}")
        sys.exit(1)


def get_backups(
    custom_api: client.CustomObjectsApi,
    namespace: str
) -> List[Dict[str, Any]]:
    """Get all backups in a given namespace."""
    try:
        response = custom_api.list_namespaced_custom_object(
            group=BACKUP_GROUP,
            version=BACKUP_VERSION,
            namespace=namespace,
            plural=BACKUP_PLURAL
        )
        backups = response.get("items", [])
        return backups
    except ApiException as e:
        if e.status == 404:
            logger.debug(f"Backup CRD not found in namespace {namespace}")
            return []
        logger.error(f"Failed to list backups in namespace {namespace}: {e}")
        return []


def parse_timestamp(timestamp_str: str) -> Optional[datetime]:
    """Parse ISO 8601 timestamp string to datetime object."""
    try:
        # Handle both formats with and without 'Z' suffix
        if timestamp_str.endswith('Z'):
            timestamp_str = timestamp_str[:-1] + '+00:00'
        return datetime.fromisoformat(timestamp_str)
    except (ValueError, AttributeError) as e:
        logger.error(f"Failed to parse timestamp '{timestamp_str}': {e}")
        return None


def is_backup_eligible_for_deletion(
    backup: Dict[str, Any],
    threshold_date: datetime
) -> bool:
    """
    Check if a backup is eligible for deletion.
    
    Criteria:
    1. status.phase must be "completed"
    2. status.stoppedAt must exist and be older than threshold_date
    """
    status = backup.get("status", {})
    phase = status.get("phase")
    stopped_at_str = status.get("stoppedAt")
    
    # Check phase
    if phase != "completed":
        return False
    
    # Check stoppedAt timestamp
    if not stopped_at_str:
        logger.debug(
            f"Backup {backup['metadata']['name']} has no stoppedAt timestamp"
        )
        return False
    
    stopped_at = parse_timestamp(stopped_at_str)
    if not stopped_at:
        return False
    
    # Ensure timezone-aware comparison
    if stopped_at.tzinfo is None:
        stopped_at = stopped_at.replace(tzinfo=timezone.utc)
    
    return stopped_at < threshold_date


def delete_backup(
    custom_api: client.CustomObjectsApi,
    namespace: str,
    backup_name: str,
    dry_run: bool = False
) -> bool:
    """Delete a backup CRD."""
    try:
        if dry_run:
            logger.info(
                f"[DRY RUN] Would delete backup '{backup_name}' "
                f"in namespace '{namespace}'"
            )
            return True
        
        custom_api.delete_namespaced_custom_object(
            group=BACKUP_GROUP,
            version=BACKUP_VERSION,
            namespace=namespace,
            plural=BACKUP_PLURAL,
            name=backup_name,
            body=client.V1DeleteOptions(propagation_policy="Foreground")
        )
        logger.info(
            f"Successfully deleted backup '{backup_name}' in namespace '{namespace}'"
        )
        return True
    except ApiException as e:
        logger.error(
            f"Failed to delete backup '{backup_name}' in namespace '{namespace}': {e}"
        )
        return False


def main():
    """Main function."""
    parser = argparse.ArgumentParser(
        description="Delete CloudNative PostgreSQL backups older than a specified number of days"
    )
    parser.add_argument(
        "--days",
        type=int,
        default=60,
        help="Delete backups older than this many days (default: 60)"
    )
    parser.add_argument(
        "--namespace",
        type=str,
        default=None,
        help="Only process this namespace (default: all namespaces)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be deleted without actually deleting"
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Set logging level (default: INFO)"
    )
    
    args = parser.parse_args()
    logger.setLevel(args.log_level)
    
    # Load Kubernetes configuration
    load_kubernetes_config()
    
    # Create API clients
    v1_api = client.CoreV1Api()
    custom_api = client.CustomObjectsApi()
    
    # Calculate threshold date
    threshold_date = datetime.now(timezone.utc) - timedelta(days=args.days)
    logger.info(
        f"Looking for backups older than {args.days} days "
        f"(threshold: {threshold_date.isoformat()})"
    )
    
    # Determine namespaces to process
    if args.namespace:
        namespaces = [args.namespace]
        logger.info(f"Processing namespace: {args.namespace}")
    else:
        namespaces = get_all_namespaces(v1_api)
    
    # Statistics
    total_backups = 0
    backups_to_delete = 0
    backups_deleted = 0
    
    # Process each namespace
    for namespace in namespaces:
        logger.info(f"Processing namespace: {namespace}")
        backups = get_backups(custom_api, namespace)
        
        total_backups += len(backups)
        logger.info(f"Found {len(backups)} total backups in namespace {namespace}")
        
        # Check each backup
        for backup in backups:
            backup_name = backup["metadata"]["name"]
            
            if is_backup_eligible_for_deletion(backup, threshold_date):
                backups_to_delete += 1
                stopped_at = backup.get("status", {}).get("stoppedAt", "N/A")
                logger.info(
                    f"Backup '{backup_name}' eligible for deletion "
                    f"(stoppedAt: {stopped_at})"
                )
                
                if delete_backup(custom_api, namespace, backup_name, args.dry_run):
                    backups_deleted += 1
    
    # Print summary
    logger.info("=" * 60)
    logger.info("Backup Deletion Summary")
    logger.info("=" * 60)
    logger.info(f"Total backups found: {total_backups}")
    logger.info(f"Backups considered for deletion: {backups_to_delete}")
    logger.info(f"Backups successfully deleted: {backups_deleted}")
    
    if args.dry_run:
        logger.info("(DRY RUN MODE - No backups were actually deleted)")
    
    logger.info("=" * 60)


if __name__ == "__main__":
    main()
