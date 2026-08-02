import base64, json, uuid
from datetime import datetime, timezone
import boto3
from botocore.client import Config
from sqlalchemy import select, func, text
from sqlalchemy.orm import Session
from .config import get_settings
from .models import *
from .schemas import *

class StorageService:
    """S3-compatible object storage adapter used by uploads and delivery APIs."""
    def __init__(self):
        s=get_settings(); self.bucket=s.s3_bucket
        common=dict(aws_access_key_id=s.s3_access_key,aws_secret_access_key=s.s3_secret_key,config=Config(signature_version="s3v4"),region_name="us-east-1")
        self.client=boto3.client("s3",endpoint_url=s.s3_endpoint_url,**common)
        self.public_client=boto3.client("s3",endpoint_url=s.s3_public_endpoint_url,**common)
    def start_upload(self,key:str,content_type:str): return self.client.create_multipart_upload(Bucket=self.bucket,Key=key,ContentType=content_type)["UploadId"]
    def part_url(self,key:str,upload_id:str,part_number:int): return self.public_client.generate_presigned_url("upload_part",Params={"Bucket":self.bucket,"Key":key,"UploadId":upload_id,"PartNumber":part_number},ExpiresIn=3600)
    def complete(self,key:str,upload_id:str,parts:list[dict]): return self.client.complete_multipart_upload(Bucket=self.bucket,Key=key,UploadId=upload_id,MultipartUpload={"Parts":parts})
    def download_url(self,key:str): return self.public_client.generate_presigned_url("get_object",Params={"Bucket":self.bucket,"Key":key},ExpiresIn=900)

storage=StorageService()

def encode_cursor(dt:datetime,id_:str)->str: return base64.urlsafe_b64encode(f"{dt.isoformat()}|{id_}".encode()).decode()
def decode_cursor(cur:str):
    raw=base64.urlsafe_b64decode(cur.encode()).decode(); a,b=raw.rsplit("|",1); return datetime.fromisoformat(a),b

def search_assets(db:Session,user:User,req:AssetSearchRequest)->AssetSearchResponse:
    q=select(Asset).where(Asset.tenant_id==user.tenant_id,Asset.status!="deleted")
    if req.asset_types: q=q.where(Asset.asset_type.in_(req.asset_types))
    if req.statuses: q=q.where(Asset.status.in_(req.statuses))
    if req.query: q=q.where((Asset.filename.ilike(f"%{req.query}%")) | (Asset.object_key.ilike(f"%{req.query}%")))
    if req.cursor:
        dt,id_=decode_cursor(req.cursor); q=q.where((Asset.created_at<dt)|((Asset.created_at==dt)&(Asset.id<id_)))
    q=q.order_by(Asset.created_at.desc(),Asset.id.desc()).limit(req.page_size+1)
    rows=list(db.scalars(q)); more=len(rows)>req.page_size; rows=rows[:req.page_size]
    count=db.scalar(select(func.count()).select_from(Asset).where(Asset.tenant_id==user.tenant_id,Asset.status!="deleted")) or 0
    items=[{"id":a.id,"asset_type":a.asset_type,"media_type":a.media_type,"filename":a.filename,"size_bytes":a.size_bytes,"status":a.status,"metadata":a.metadata_json,"created_at":a.created_at.isoformat()} for a in rows]
    return AssetSearchResponse(items=items,total=count,next_cursor=encode_cursor(rows[-1].created_at,rows[-1].id) if more else None)

def lineage(db:Session,user:User,asset_id:str,direction:str,max_depth:int=8):
    asset=db.get(Asset,asset_id)
    if not asset or asset.tenant_id!=user.tenant_id: raise ValueError("Asset not found")
    if direction=="ancestors":
      sql=text("""WITH RECURSIVE graph(asset_id, depth) AS (SELECT ti.asset_id,1 FROM transformation_outputs o JOIN transformation_inputs ti USING(transformation_id) WHERE o.asset_id=:id UNION SELECT ti.asset_id,g.depth+1 FROM graph g JOIN transformation_outputs o ON o.asset_id=g.asset_id JOIN transformation_inputs ti USING(transformation_id) WHERE g.depth<:depth) SELECT DISTINCT asset_id,MIN(depth) depth FROM graph GROUP BY asset_id ORDER BY depth""")
    else:
      sql=text("""WITH RECURSIVE graph(asset_id, depth) AS (SELECT o.asset_id,1 FROM transformation_inputs i JOIN transformation_outputs o USING(transformation_id) WHERE i.asset_id=:id UNION SELECT o.asset_id,g.depth+1 FROM graph g JOIN transformation_inputs i ON i.asset_id=g.asset_id JOIN transformation_outputs o USING(transformation_id) WHERE g.depth<:depth) SELECT DISTINCT asset_id,MIN(depth) depth FROM graph GROUP BY asset_id ORDER BY depth""")
    found=db.execute(sql,{"id":asset_id,"depth":max_depth}).mappings().all()
    ids=[r["asset_id"] for r in found]; assets={a.id:a for a in db.scalars(select(Asset).where(Asset.id.in_(ids)))} if ids else {}
    return [{"id":i,"depth":r["depth"],"filename":assets[i].filename,"asset_type":assets[i].asset_type,"status":assets[i].status} for r in found if (i:=r["asset_id"]) in assets]
