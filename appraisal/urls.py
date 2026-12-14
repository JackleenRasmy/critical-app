from django.urls import path

from . import views

urlpatterns = [
    path("", views.workspace, name="workspace"),
    path("appraisals/<int:pk>/", views.appraisal_detail, name="appraisal_home"),
    path("appraisals/<int:pk>/status/", views.appraisal_status, name="appraisal_status"),
    path("appraisals/<int:pk>/design/", views.confirm_design, name="confirm_design"),
    path("appraisals/<int:pk>/retry/", views.retry, name="retry"),
    path("appraisals/<int:pk>/delete/", views.delete_appraisal, name="delete_appraisal"),
    path("appraisals/<int:pk>/approve/", views.approve, name="approve"),
    path("appraisals/<int:pk>/casp/<int:answer_id>/", views.casp_update, name="casp_update"),
    path("appraisals/<int:pk>/score/<int:score_id>/", views.score_update, name="score_update"),
    path("appraisals/<int:pk>/regenerate/<str:part>/", views.regenerate_part, name="regenerate_part"),
    path("appraisals/<int:pk>/edit/<str:part>/<str:key>/", views.edit_text, name="edit_text"),
    path("appraisals/<int:pk>/export/<str:fmt>/", views.export, name="export"),
    path("appraisals/<int:pk>/page/<int:number>/", views.page_text, name="page_text"),
    path("appraisals/<int:pk>/publication.pdf", views.publication_file, name="publication_file"),
    path("appraisals/<int:pk>/<str:tab>/", views.appraisal_detail, name="appraisal"),
    path("library/", views.library, name="library"),
    path("library/upload/", views.library_upload, name="library_upload"),
    path("library/<int:pk>/", views.library_detail, name="library_detail"),
    path("library/<int:pk>/action/", views.library_action, name="library_action"),
    path("scoring/", views.scoring_method, name="scoring_method"),
    path("scoring/<slug:design_key>/", views.scoring_update, name="scoring_update"),
]
