from sqlalchemy import Column, Integer, String, Boolean, DateTime
from database import Base
from datetime import datetime

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=True)
    email = Column(String, unique=True, index=True, nullable=False)
    fb_link = Column(String, nullable=False)
    flight_hu = Column(String, nullable=False)  # Outbound (e.g., BUD -> JFK)
    flight_hu_date = Column(String, nullable=True)
    flight_usa = Column(String, nullable=False) # Return (e.g., JFK -> BUD)
    flight_usa_date = Column(String, nullable=True)
    travel_group_token = Column(String, unique=True, index=True, nullable=True)
    only_full_match = Column(Boolean, default=False, nullable=False)
    privacy_consent = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    delete_token = Column(String, nullable=True)  # UUID for delete requests
    delete_token_expires_at = Column(DateTime, nullable=True)  # 15-min expiry
