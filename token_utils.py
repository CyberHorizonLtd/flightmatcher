from datetime import datetime, timedelta
import uuid


def generate_chained_uuid_token():
    """Generate a 4-part UUID token for URLs and secure identifiers"""
    parts = [str(uuid.uuid4()) for _ in range(4)]
    return "-".join(parts)


def generate_delete_token():
    """Generate a 4-part UUID token for delete requests"""
    return generate_chained_uuid_token()


def get_token_expiry():
    """Get expiry time (15 minutes from now)"""
    return datetime.utcnow() + timedelta(minutes=15)


def is_token_valid(token_expires_at):
    """Check if a delete token is still valid"""
    if not token_expires_at:
        return False
    return datetime.utcnow() < token_expires_at
