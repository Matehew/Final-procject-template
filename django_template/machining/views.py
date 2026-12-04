from django.shortcuts import render

from . import engine
from .forms import JobForm
from .models import Material, Tool


def index(request):
    form = JobForm(request.GET or None)
    results = rejected = None
    job = None
    if request.GET and form.is_valid():
        job = engine.Job(**form.cleaned_data)
        results, rejected = engine.recommend(job)
    return render(
        request,
        "machining/index.html",
        {"form": form, "results": results, "rejected": rejected, "job": job},
    )


def tools(request):
    qs = Tool.objects.select_related("manufacturer").prefetch_related("cutting_data")
    return render(request, "machining/tools.html", {"tools": qs})


def materials(request):
    return render(request, "machining/materials.html", {"materials": Material.objects.all()})
