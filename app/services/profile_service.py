from typing import List, Optional, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_
from datetime import datetime

from app.models.profile import Profile
from app.models.computer import Computer
from app.models.proxy import Proxy
from app.schemas.profile import ProfileCreate, ProfileUpdate
from app.integrations.adspower_client import AdsPowerClient
from app.utils.profile_generator import ProfileGenerator


class ProfileService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create_profile(self, profile_in: ProfileCreate) -> Profile:
        """Create a new browser profile"""
        
        # Get computer
        result = await self.db.execute(
            select(Computer).where(Computer.id == profile_in.computer_id)
        )
        computer = result.scalar_one_or_none()
        if not computer:
            raise ValueError(f"Computer {profile_in.computer_id} not found")
        
        # Get proxy if specified
        proxy = None
        if profile_in.proxy_id:
            result = await self.db.execute(
                select(Proxy).where(Proxy.id == profile_in.proxy_id)
            )
            proxy = result.scalar_one_or_none()
            if not proxy:
                raise ValueError(f"Proxy {profile_in.proxy_id} not found")
        
        # Generate profile config
        profile_config = ProfileGenerator.generate_profile(
            name=profile_in.name,
            age=profile_in.age,
            gender=profile_in.gender,
            country=profile_in.country,
            city=profile_in.city,
            device_type=profile_in.device_type
        )
        
        # Create profile in AdsPower
        adspower_client = AdsPowerClient(
            api_url=computer.adspower_api_url,
            api_key=computer.adspower_api_key
        )
        
        # Construir fingerprint_config
        fingerprint_config = {
            "automatic_timezone": "1",
            "timezone": profile_config.get("timezone", "America/New_York"),
            "webrtc": "proxy",
            "location": "proxy",
            "language": [profile_config.get("language", "en-US")],
            "page_language": [profile_config.get("language", "en-US")],
            "ua": profile_config.get("user_agent", ""),
            "screen_resolution": profile_config.get("screen_resolution", "1920x1080"),
            "fonts": ["all"],
            "canvas": "1",
            "webgl_image": "1",
            "webgl": "1",
            "audio": "1",
            "do_not_track": "0",
            "hardware_concurrency": str(profile_config.get("hardware_concurrency", 4)),
            "device_memory": str(profile_config.get("device_memory", 4)),
            "flash": "block"
        }
        
        adspower_data = {
            "name": profile_in.name,
            "group_id": "0",
            "fingerprint_config": fingerprint_config
        }
        
        # ✅ Formato correcto de proxy para AdsPower
        if proxy:
            # Mapear tipos de proxy
            proxy_type_map = {
                "http": "http",
                "https": "https",
                "socks5": "socks5",
                "mobile": "http",  # Mobile proxies suelen ser HTTP
                "residential": "http",
                "datacenter": "http"
            }
            
            adspower_data["user_proxy_config"] = {
                "proxy_soft": "other",
                "proxy_type": proxy_type_map.get(proxy.proxy_type, "http"),
                "proxy_host": proxy.host,
                "proxy_port": proxy.port,  # ✅ INT, no string
                "proxy_user": proxy.username or "",
                "proxy_password": proxy.password or ""
            }
        
        # Create in AdsPower
        adspower_response = await adspower_client.create_profile(adspower_data)
        
        if adspower_response.get("code") != 0:
            raise RuntimeError(f"Failed to create profile in AdsPower: {adspower_response.get('msg')}")
        
        adspower_profile_id = adspower_response["data"]["id"]
        
        # Create in database
        db_profile = Profile(
            computer_id=profile_in.computer_id,
            proxy_id=profile_in.proxy_id,
            adspower_profile_id=adspower_profile_id,
            name=profile_in.name,
            age=profile_in.age,
            gender=profile_in.gender,
            country=profile_in.country,
            city=profile_in.city,
            timezone=profile_in.timezone,
            language=profile_in.language,
            device_type=profile_in.device_type,
            device_name=profile_in.device_name,
            interests=profile_in.interests,
            tags=profile_in.tags,
            meta_data=profile_in.meta_data,
            notes=profile_in.notes,
            status="active",
            warmup_status="not_started" if profile_in.auto_warmup else "not_required",
            warmup_progress=0
        )
        
        self.db.add(db_profile)
        await self.db.commit()
        await self.db.refresh(db_profile)
        
        return db_profile

    async def get_profile(self, profile_id: int) -> Optional[Profile]:
        result = await self.db.execute(
            select(Profile).where(Profile.id == profile_id)
        )
        return result.scalar_one_or_none()

    async def list_profiles(
        self,
        computer_id: Optional[int] = None,
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 100
    ) -> List[Profile]:
        query = select(Profile)
        
        conditions = []
        if computer_id:
            conditions.append(Profile.computer_id == computer_id)
        if status:
            conditions.append(Profile.status == status)
        
        if conditions:
            query = query.where(and_(*conditions))
        
        query = query.offset(skip).limit(limit)
        
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def update_profile(
        self,
        profile_id: int,
        profile_update: ProfileUpdate
    ) -> Profile:
        profile = await self.get_profile(profile_id)
        if not profile:
            raise ValueError(f"Profile {profile_id} not found")
        
        update_data = profile_update.model_dump(exclude_unset=True)
        
        for field, value in update_data.items:
            setattr(profile, field, value)
        
        profile.updated_at = datetime.utcnow()
        
        await self.db.commit()
        await self.db.refresh(profile)
        
        return profile

    async def delete_profile(self, profile_id: int) -> bool:
        profile = await self.get_profile(profile_id)
        if not profile:
            return False
        
        result = await self.db.execute(
            select(Computer).where(Computer.id == profile.computer_id)
        )
        computer = result.scalar_one_or_none()
        
        if computer:
            try:
                adspower_client = AdsPowerClient(
                    api_url=computer.adspower_api_url,
                    api_key=computer.adspower_api_key
                )
                await adspower_client.delete_profile([profile.adspower_profile_id])
            except Exception as e:
                print(f"Failed to delete from AdsPower: {e}")
        
        await self.db.delete(profile)
        await self.db.commit()
        
        return True
