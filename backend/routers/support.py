"""Kullanıcı destek, özellik isteği ve hata bildirimi API uç noktaları."""
from fastapi import APIRouter, BackgroundTasks, Body, Depends

from core.security import _resolve_current_user
from models.schemas import SupportTicketCreateRequest
from services.support_service import (
    create_support_ticket,
    dispatch_support_ticket_email,
    list_user_support_tickets,
)

router = APIRouter(prefix="/api/support", tags=["support"])


@router.post("/tickets")
def submit_support_ticket(
    background_tasks: BackgroundTasks,
    data: SupportTicketCreateRequest = Body(...),
    current_user: dict = Depends(_resolve_current_user),
):
    """Kullanıcının Bize Ulaşın veya Hata Raporu mesajını kaydeder ve admin e-postasına bildirir."""
    ticket = create_support_ticket(
        user=current_user,
        category=data.category,
        message=data.message,
        subject=data.subject,
        metadata=data.metadata,
        attachment_data=data.attachment_data,
        attachment_name=data.attachment_name,
    )
    background_tasks.add_task(dispatch_support_ticket_email, ticket)
    return {
        "success": True,
        "message": "Mesajınız destek ekibimize iletildi.",
        "ticket": {
            "id": ticket["id"],
            "category": ticket["category"],
            "status": ticket["status"],
            "created_at": ticket["created_at"],
        },
    }


@router.get("/tickets/my")
def get_my_support_tickets(current_user: dict = Depends(_resolve_current_user)):
    """Kullanıcının kendi gönderdiği destek ve geri bildirim taleplerini listeler."""
    return {"tickets": list_user_support_tickets(int(current_user["id"]))}
