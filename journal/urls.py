from django.urls import path

from . import views

urlpatterns = [
    path("my/", views.my_work, name="my_work"),
    path("my/item/<int:item_id>/", views.my_item, name="my_item"),
    path("my/op/<int:op_id>/", views.my_op, name="my_op"),
    path("journal/", views.journal_list, name="journal_list"),
    path("journal/add/", views.journal_add, name="journal_add"),
    path("journal/quick-create/<str:kind>/", views.quick_create_work_reference, name="quick_create_work_reference"),
    path("journal/pending/", views.pending_list, name="pending_list"),
    path("journal/entry/<int:pk>/", views.entry_detail, name="entry_detail"),
    path("orders/<int:order_pk>/items/<int:item_pk>/work/", views.item_work, name="item_work"),
]
