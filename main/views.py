from django.shortcuts import render, get_object_or_404, redirect
from django.http import Http404, HttpResponseRedirect, FileResponse, JsonResponse
from django.urls import reverse_lazy, reverse
from django.utils import timezone
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin, LoginRequiredMixin
from django.contrib.auth.decorators import login_required, permission_required, user_passes_test
from django.contrib.messages.views import SuccessMessageMixin
from django.views import View
from django.views.generic.list import ListView
from django.views.generic.dates import YearArchiveView
from django.views.generic.detail import DetailView
from django.views.generic.edit import FormMixin
from django.views.generic import CreateView, UpdateView, TemplateView, FormView
from django.forms import inlineformset_factory
from django.db.models import Sum, Max, Min, OuterRef, Subquery, Q, Prefetch, F, Avg, Count
from django.db.models.functions import Coalesce
from functools import wraps
from django.core.exceptions import PermissionDenied

from .models import Image, Event, Competition, CompetitionType, Person, Member, User, Blurb, \
    Gallery, VoteOption, Vote, Award, AwardType, Subject, Position, Newsletter, Resource
from .forms import *
from .utils import pick_a_pic, get_exif_data
from datetime import timedelta
import subprocess
import calendar
from collections import defaultdict

class ProfileView(LoginRequiredMixin, DetailView):
    """Displays a member profile and competition entries grouped by year."""

    login_url = "accounts/login/"
    redirect_field_name = "redirect_to"
    model = Member
    template_name = 'main/member_profile.html'
    
    def get_context_data(self, **kwargs):
        """Builds template context with the member's competition entries by year.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary including yearly entry groupings.
        """
        context = super().get_context_data(**kwargs)
        person = context['member'].person
        
        images = {}
        
        #Get oldest image
        oldest_entry = Image.objects.filter(author=person).aggregate(Min('competitions__entries_close'))
        oldest_entry_date = oldest_entry['competitions__entries_close__min']
        if oldest_entry_date:
            firstyear =  oldest_entry_date.year
        
        for year in range(timezone.now().year, (firstyear - 1), -1):
            entries = {
                'year': year,
                'images': Image.objects.filter(author = person,
                                                competitions__judging_closes__year = year
                                                ).order_by('competitions__judging_closes').distinct()
            }
            images[year] = entries
            context['images'] = images
        return context
    
    
class MemberListView(PermissionRequiredMixin, ListView):
    """Displays club members and committee members for authorized users."""

    model = Member
    permission_required = "main.change_member"
    template_name = 'main/membership_list.html'
    context_object_name = 'members'
    
    def get_context_data(self, **kwargs):
        """Adds ordered committee users to the template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary including the committee queryset.
        """
        context = super().get_context_data(**kwargs)
        context['committee'] = User.objects.filter(groups__name='Committee').order_by('person__position__order')     
        return context
    

class MainGalleryView(ListView):
    """Displays up to 200 recent awarded images on the front page.

    Includes images with ``display_award=True`` from completed events,
    excluding competitions where ``display_awarded`` is disabled.
    """

    model = Image
    template_name = 'main/maingallery.html'
    context_object_name = 'images'
    
    #annotate needed to prevent image duplicates
    #exclude image objects with no image file
    def get_queryset(self):
        """Returns up to 200 recent awarded images from completed events.

        Returns:
            QuerySet[Image]: Filtered and ordered queryset of awarded images.
        """
        latest_judging = Award.objects.filter(
        image=OuterRef('pk'),
        competition__isnull=False
        ).order_by('-competition__judging_closes').values('competition__judging_closes')[:1]

        images = Image.objects.filter(
            photo__icontains='photo',
            award__competition__event__ends__lt = timezone.now(),
            award__type__display_award=True
        ).annotate(
            max_end=Subquery(latest_judging)
        ).distinct().order_by('-max_end')
        
        images = images.exclude(competitions__display_awarded=False)[:200]

        return images
    
    # context object to allow showing of print voting button
    def get_context_data(self, **kwargs):
        """Adds active print voting availability flag to the template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary including ``print_voting``.
        """
        context = super().get_context_data(**kwargs)
        context['print_voting'] = False
        now = timezone.now()

        competitions = Competition.objects.filter(
            event__starts__lte=now,
            event__ends__gte=now,
            type__type__icontains = "print"
            )
        if competitions:
            context['print_voting'] = True
    
        return context

class AboutUsView(View):
    """Renders the About Us page from a configurable ``Blurb`` record."""

    template_name = 'main/about_us.html'
    
    def get(self, request):
        """Renders the About Us blurb or an error page if missing.

        Args:
            request: The incoming HTTP request.

        Returns:
            HttpResponse: Rendered About Us or error template response.
        """
        blurb = Blurb.objects.filter(name="About Us").first()
        if blurb:
            return render(request, self.template_name, {'object': blurb})
        else:
            # Handle the case when the object is not found (e.g., return an error page)
            return render(request, 'main/error.html')
 
class NewslettersView(YearArchiveView):
    """Displays club newsletters archived by year."""

    model = Newsletter
    date_field = 'issue_date'
    make_object_list = True
    context_object_name = 'newsletters'
    template_name = 'main/news.html'
    
    def get_year(self):
        """Returns the target year from the view attribute, URL kwargs, or current year.

        Returns:
            int: Year for which newsletters should be displayed.
        """
        year = self.year
        if year is None:
            try:
                year = self.kwargs["year"]
            except:
                year = timezone.now().year
        return year
    
    def get_queryset(self):
        """Returns newsletters for the active year, falling back to the prior year.

        Returns:
            QuerySet[Newsletter]: Newsletters ordered by issue date.
        """
        year = self.get_year()
        news = Newsletter.objects.filter(issue_date__year=year).order_by('issue_date')
        if news:
            return news
        else:
            year = self.get_year() - 1
            news = Newsletter.objects.filter(issue_date__year=year).order_by('issue_date')
            return news
    
    def get_context_data(self, **kwargs):
        """Adds previous and next available newsletter years to the context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary with navigation year bounds.
        """
        context = super().get_context_data(**kwargs)
        year = self.get_year()
        context['next_year'] = None
        context['previous_year'] = None
        if Newsletter.objects.filter(issue_date__year=(year - 1)):
            context['previous_year'] = year - 1
        if Newsletter.objects.filter(issue_date__year=(year + 1)):
            context['next_year'] = year + 1
        return context

class EventsView(YearArchiveView):
    """Lists events, competitions, and galleries grouped by year and month."""

    model = Event
    date_field = 'starts'
    make_object_list = True
    allow_future = True
    context_object_name = 'events'
    template_name = 'main/new_events.html'
    
    def get_year(self):
        """Returns the target year from the view attribute, URL kwargs, or current year.

        Returns:
            int: Year for which events should be displayed.
        """
        year = self.year
        if year is None:
            try:
                year = self.kwargs["year"]
            except:
                year = timezone.now().year
        return year
    
    def get_queryset(self):
        """Returns events starting in the selected year with related items prefetched.

        Returns:
            QuerySet[Event]: Events for the target year.
        """
        year = self.get_year()
        return Event.objects.filter(starts__year=year).prefetch_related('competition_set', 'gallery_set')
    
    def get_context_data(self, **kwargs):
        """Groups events by month, populates fallback images, and adds status flags.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary with monthly events and voting state.
        """
        context = super().get_context_data(**kwargs)
        year = self.get_year()
        context['next_year'] = None
        context['previous_year'] = None
        if Event.objects.filter(starts__year=(year - 1)):
            context['previous_year'] = year - 1
        if Event.objects.filter(starts__year=(year + 1)):
            context['next_year'] = year + 1
        events_by_month = defaultdict(list)
        events = self.object_list
        for event in events:
            month = event.starts.strftime('%B')
            events_by_month[month].append(event)
            if not event.image:
                if event.competition_set.exists():
                    try:
                        image = pick_a_pic(event.id)
                        if image:
                            event.image = image
                            event.save()
                    except Exception as e:
                        print(f"Error setting image for event {event.id}: {e}")
        context['events_by_month'] = dict(events_by_month)
        context['months'] = list(calendar.month_name)[1:]
        context['right_now'] = timezone.now()
        context['print_voting'] = False
        print_comps_now = Competition.objects.filter(
            event__starts__lte=context['right_now'],
            event__ends__gte=context['right_now'],
            type__type__icontains = "print"
            )
        if print_comps_now:
            context['print_voting'] = True
        return context

@permission_required("main.change_event")
def generate_pdf_thumbnail(pdf_path, thumbnail_path):
    """Converts the first page of a PDF into a PNG thumbnail image.

    Args:
        pdf_path: Path to the source PDF file.
        thumbnail_path: Output path for the generated PNG image.
    """
    cmd = [
        "pdf2image",
        "-png",         # Output format (you can choose PNG or JPEG)
        "-f", "1",      # First page
        "-l", "1",      # Last page (first page in this case)
        pdf_path,
        thumbnail_path  # Output image path
    ]
    subprocess.run(cmd)

    # Usage
    # pdf_path = "path/to/your.pdf"
    #thumbnail_path = "path/to/your/thumbnail.png"

    # generate_pdf_thumbnail(pdf_path, thumbnail_path)


class EventDetailView(DetailView):
    """Displays details, galleries, entries, and awards for a single event."""

    model = Event
    template_name = 'main/new_event_detail.html'

    def get_context_data(self, **kwargs):
        """Assembles competitions, awards, gallery images, and user entry data.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary for rendering event details.
        """
        context = super().get_context_data(**kwargs)

        event = context['object']

        context['comps'] = Competition.objects.filter(event=event)

        context['subject'] = Subject.objects.filter(
            competition__event=event,
            competition__type__type__contains='Set Digital'
        ).first()

        context['judge'] = Judge.objects.filter(
            competition__event=event
        ).first()

        context['user'] = self.request.user
        context['galleries'] = Gallery.objects.filter(event=event)

        context['print_voting'] = False
        print_comps_now = Competition.objects.filter(
            event__starts__lte=timezone.now(),
            event__ends__gte=timezone.now(),
            type__type__icontains = "print"
            )
        if print_comps_now:
            context['print_voting'] = True

        user_images = Image.objects.none()

        # ------------------------------
        # Gallery images by gallery
        # ------------------------------
        context['gallery_images_by_gallery'] = {
            gallery: Image.objects.filter(galleries=gallery).order_by('author')
            for gallery in context['galleries']
        }

        # ------------------------------
        # Loop over competitions
        # ------------------------------
        countcomps = 0
        for comp in context['comps']:

            # --------------------------
            # User images for this comp
            # --------------------------
            try:
                user_images |= Image.objects.filter(
                    author=self.request.user.person,
                    competitions=comp
                )
            except Exception:
                pass

        # --------------------------
        # Awards per comp 
        # --------------------------
        
        for comp in context['comps']:
            comp.judges_awards = Award.objects.filter(
                competition=comp,
                type__awarded_by__judge=True
            ).order_by('-type__points')

            comp.member_awards = Award.objects.filter(
                competition=comp,
                type__awarded_by__members=True
            ).order_by('-type__points')

            if not comp.member_awards and comp.members_vote:
                if comp.judging_closes < timezone.now() and comp.event.starts < timezone.now():
                    count_votes(comp)
                    comp.member_awards = Award.objects.filter(
                        competition=comp,
                        type__awarded_by__members=True
                    ).order_by('-type__points')
        # comp_judge_awards = Award.objects.filter(
        #     competition=comp,
        #     type__awarded_by__judge=True
        # ).order_by('-type__points')

        # context['judge_awards'] |= comp_judge_awards

        # AWARDED IMAGES FOR THIS COMPETITION
            comp.awarded_images = (
                Image.objects
                .filter(
                    award__type__display_image=True,
                    award__competition=comp,
                )
                .annotate(
                    total_points=Coalesce(
                        Sum(
                            'award__type__points',
                        ),
                        0  # treat NULL as 0
                    )
                )
                .prefetch_related(
                    Prefetch(
                        'award_set',
                        queryset=Award.objects.filter(competition=comp).select_related('type'),
                        to_attr='comp_awards'
                    )
                )
                .distinct()
                .order_by('-total_points', 'title')
            )
            
            if comp.judge_awards and comp.members_vote:
                print("judge and members")
                if comp.judges_awards and comp.member_awards:
                    countcomps += 1
            elif comp.judge_awards and not comp.members_vote:
                print(str(comp) + " judge only")
                if comp.judge_awards:
                    countcomps += 1
            elif not comp.judge_awards and comp.members_vote:
                print(str(comp) + " members only")
                if comp.member_awards:
                    countcomps += 1

        context['all_awarded'] = False
        if len(context['comps']) == countcomps and countcomps > 0:
            context['all_awarded'] = True

        # ------------------------------
        # User images flags
        # ------------------------------
        if user_images:
            context['user_images'] = user_images

            for comp in context['comps']:
                comp.has_entries = user_images.filter(
                    competitions=comp
                ).exists()

                comp.has_one_entry_rule = comp.type.rules.filter(
                    rule="One Entry"
                ).exists()

        # context object to allow showing of print voting button
        context['print_voting'] = False
        now = timezone.now()

        competitions = Competition.objects.filter(
            event__starts__lte=now,
            event__ends__gte=now,
            type__type__icontains = "print"
            )
        if competitions:
            context['print_voting'] = True

        return context

def remove_entry(request, comp_id, img_id):
    """Removes an image entry from a competition and redirects to its event.

    Args:
        request: The incoming HTTP request.
        comp_id: Primary key of the competition.
        img_id: Primary key of the image to remove.

    Returns:
        HttpResponseRedirect: Redirect to the associated event detail page.
    """
    comp = Competition.objects.get(id=comp_id)
    image = Image.objects.get(id=img_id)
    comp.images.remove(image)
    url = reverse('event', kwargs={'pk': comp.event.id })
    return redirect(url)

class UploadEventFileView(PermissionRequiredMixin, SuccessMessageMixin, UpdateView):
    """Updates an event by attaching an existing or newly uploaded image."""

    permission_required = "main.change_event"
    model = Event  
    form_class = EventUploadForm
    template_name = 'main/event_upload_form.html'
    success_url = '/events/' + str(timezone.now().year) + '#today_bookmark'
    success_message = "Event Updated"

    def form_valid(self, form):
        """Attaches an existing or newly uploaded image to the event before saving.

        Args:
            form: The validated ``EventUploadForm`` instance.

        Returns:
            HttpResponse: Redirect response from ``super().form_valid(form)``.
        """
        # Get the cleaned data for image handling
        cleaned_data = form.cleaned_data
        existing_image = cleaned_data.get('existing_image')
        new_image = cleaned_data.get('new_image')

        # Process the selected or uploaded image
        if existing_image:
            self.object.image = existing_image
        elif new_image:
            # Save the new image and associate it with the event
            new_image_instance = Image.objects.create(
                title="Uploaded Image",
                author=self.request.user.person,  # Assuming the logged-in user is linked to Person
                photo=new_image
            )
            self.object.image = new_image_instance

        # Save the event instance
        self.object.save()

        # Add success message for the image action
        if existing_image:
            messages.success(self.request, f"Existing image '{existing_image.title}' selected.")
        elif new_image:
            messages.success(self.request, "New image uploaded and associated with the event.")
        
        return super().form_valid(form)

class CompCreateView(PermissionRequiredMixin, CreateView):
    """Creates a new competition under a specified event."""

    model = Competition
    permission_required = "main.change_competition"
    form_class = CompForm
    template_name = 'main/comp_form.html'
    
    def get_form_kwargs(self):
        """Passes ``event_id`` from URL kwargs into the competition form.

        Returns:
            dict[str, Any]: Form keyword arguments including ``event_id``.
        """
        kwargs = super(CompCreateView, self).get_form_kwargs()
        kwargs.update({'event_id': self.kwargs['event_id']})  # to pass event id to form
        return kwargs
    
    def get_context_data(self, **kwargs):
        """Adds the target event instance to the template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary including ``event``.
        """
        context = super().get_context_data(**kwargs)
        context['event'] = Event.objects.get(id=self.kwargs['event_id'])
        return context
    
    def get_success_url(self):
        """Returns the URL for the parent event detail page.

        Returns:
            str: Lazy reverse URL for the associated event.
        """
        # Redirect to the EventDetailView for the event associated with the competition
        return reverse_lazy('event', kwargs={'pk': self.kwargs['event_id']})

@permission_required("main.change_competition")
def setup_competition_night(request, event_id):
    """Creates standard print and digital competitions for a competition night.

    Creates Open (colour or mono) and Set subject competitions for both print
    and digital formats under the specified event.

    Args:
        request: The incoming HTTP request.
        event_id: Primary key of the ``Event`` to configure.

    Returns:
        HttpResponse: Rendered setup form or redirect to the event detail page.
    """

    event = Event.objects.get(pk=event_id)

    if request.method == 'POST':
        form = CompetitionNightSetupForm(request.POST)
        if form.is_valid():
            colour_or_mono = form.cleaned_data['colour_or_mono']
            set_subject = form.cleaned_data['set_subject']

            if colour_or_mono == 'colour':
                opencolourprint = CompetitionType.objects.get(active=True,
                                                         type = 'Open Colour Prints')
                competition1 = Competition.objects.create(
                        subject=Subject.objects.get(subject="Open Colour"),
                        open_for_entries=event.starts,
                        entries_close=event.starts,
                        open_for_judging=event.starts,
                        judging_closes=event.ends,
                        type=opencolourprint,
                        event=event
                )
                competition1.save()
                
                opencolourdigital = CompetitionType.objects.get(active=True,
                                                         type = 'Open Colour Digital')
                competition2 = Competition.objects.create(
                        subject=Subject.objects.get(subject="Open Colour"),
                        open_for_entries=timezone.now(),
                        entries_close=event.starts - timedelta(days = 8),
                        open_for_judging=event.starts - timedelta(days = 6),
                        judging_closes=event.ends - timedelta(days = 1),
                        type=opencolourdigital,
                        event=event
                )
                competition2.save()
            else:
                openmonoprint = CompetitionType.objects.get(active=True,
                                                         type = 'Open Mono Prints')
                competition1 = Competition.objects.create(
                        subject=Subject.objects.get(subject="Open Mono"),
                        open_for_entries=event.starts,
                        entries_close=event.starts,
                        open_for_judging=event.starts,
                        judging_closes=event.ends,
                        type=openmonoprint,
                        event=event
                )
                competition1.save()
                
                openmonodigital = CompetitionType.objects.get(active=True,
                                                         type = 'Open Mono Digital')
                competition2 = Competition.objects.create(
                        subject=Subject.objects.get(subject="Open Mono"),
                        open_for_entries=timezone.now(),
                        entries_close=event.starts - timedelta(days = 8),
                        open_for_judging=event.starts - timedelta(days = 6),
                        judging_closes=event.ends - timedelta(days = 1),
                        type=openmonodigital,
                        event=event
                )
                competition2.save()
                
            setprint = CompetitionType.objects.get(active=True,
                                                         type = 'Set Prints')
            competition3 = Competition.objects.create(
                    subject=set_subject[0],
                    open_for_entries=event.starts,
                    entries_close=event.starts,
                    open_for_judging=event.starts,
                    judging_closes=event.ends,
                    type=setprint,
                    event=event
            )
            competition3.save()
            
            setdigital = CompetitionType.objects.get(active=True,
                                                        type = 'Set Digital')
            competition4 = Competition.objects.create(
                    subject=set_subject[0],
                    open_for_entries=timezone.now(),
                    entries_close=event.starts - timedelta(days = 8),
                    open_for_judging=event.starts - timedelta(days = 6),
                    judging_closes=event.ends - timedelta(days = 1),
                    type=setdigital,
                    event=event
            )
            competition4.save()        
                        
            return redirect('event', event_id)  # Redirect to event detail page
    else:
        form = CompetitionNightSetupForm()

    return render(request, 'main/setup_competition_night.html', {'form': form, 'event': event})
      
class EnterCompetitionView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    """Handles submitting an ``Image`` entry into a competition.

    Rule validation and title capitalization are primarily handled in ``ImageForm``.
    """

    login_url = "accounts/login/"
    redirect_field_name = "redirect_to"

    model = Image
    form_class = ImageForm
    template_name = 'main/image_upload_form.html'
    success_message = "Entry Uploaded"

    def get_initial(self):
        """Provides initial form values for competition, author, and print flag.

        Returns:
            dict[str, Any]: Initial form field values.
        """
        competition = Competition.objects.get(id=self.kwargs['pk'])
        author = Person.objects.get(user=self.request.user)

        return {
            'competition': competition,
            'author': author,
            'print': 'Print' in competition.type.type,
        }

    def get_form_kwargs(self):
        """Passes competition ``pk`` and ``source_view`` to ``ImageForm``.

        Returns:
            dict[str, Any]: Keyword arguments for form instantiation.
        """
        kwargs = super().get_form_kwargs()
        kwargs.update({
            'pk': self.kwargs['pk'],
            'source_view': 'enter_competition',
        })
        return kwargs
    
    # Validation of photo done in the form
    def form_valid(self, form):
        """Saves the submitted image and links it to the target competition.

        Args:
            form: The validated ``ImageForm`` instance.

        Returns:
            HttpResponse: Redirect response from ``super().form_valid(form)``.
        """
        competition = Competition.objects.get(id=self.kwargs['pk'])

        response = super().form_valid(form)

        self.object.competitions.add(competition)

        return response

    def get_context_data(self, **kwargs):
        """Adds the target competition to the template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary including ``competition``.
        """
        context = super().get_context_data(**kwargs)
        context['competition'] = Competition.objects.get(id=self.kwargs['pk'])
        return context

    def get_success_url(self):
        """Returns the detail URL for the event owning the competition.

        Returns:
            str: Reverse URL for the associated event.
        """
        competition = Competition.objects.get(id=self.kwargs['pk'])
        return reverse('event', kwargs={'pk': competition.event.id})

class ViewEntriesView(LoginRequiredMixin, TemplateView):
    """Displays entries for a competition, including EXIF metadata for officers."""

    login_url = "accounts/login/"
    redirect_field_name = "next"
    template_name = 'main/view_entries.html'

    def get_context_data(self, **kwargs):
        """Builds context with competition entries, image IDs, and EXIF info.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary for viewing competition entries.
        """
        context = super().get_context_data(**kwargs)
        context['competition'] = Competition.objects.get(id=self.kwargs['competition_id'])
        images = context['competition'].images.all().order_by('title', 'id')
        image_index = []
        posns = ""
        for pos in self.request.user.person.position.all():
            posns = posns + pos.position
        if any(role in posns for role in ["President", "Competition", "Webmaster"]):
            for img in images:
                image_index.append(img.id) 
                try:
                    exif_data = get_exif_data(img.photo)
                    img.dimensions = f"{img.photo.width}x{img.photo.height}" if img.photo else "Unknown"
                    img.capture_date = exif_data.get('DateTimeOriginal', 'Unknown')
                except Exception as e:
                    img.dimensions = "Unknown"
                    img.capture_date = "Unknown"
        else:
            for image in images:
                image_index.append(image.id)    
        context['images'] = images
        context['image_index'] = image_index
        context['voting'] = False         
        return context
    
class ListEntriesView(LoginRequiredMixin, TemplateView):
    """Displays a list of images entered into a competition."""

    login_url = "accounts/login/"
    redirect_field_name = "next"
    template_name = 'main/entries_list.html'

    def get_context_data(self, **kwargs):
        """Adds the competition and its entered images to the template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary with ``competition`` and ``images``.
        """
        context = super().get_context_data(**kwargs)
        context['competition'] = Competition.objects.get(id=self.kwargs['competition_id'])
        if "Prints" in context['competition'].type.type:
            print_number_qs = (
                PrintImage.objects
                .filter(competition=context['competition'], image=OuterRef("pk"))
                .values("number")[:1]
            )
            context['images'] = (
                Image.objects
                .filter(competitions=context['competition'])
                .select_related("author")
                .annotate(print_number=Subquery(print_number_qs))
                .order_by(F("print_number").asc(nulls_last=True), "title", "id")
            )
        else:
            context['images'] = context['competition'].images.all().order_by('title', 'id')
        return context

class MemberVotingView(LoginRequiredMixin, View):
    """Handles member voting on competition entries via GET and POST."""

    login_url = "accounts/login/"
    redirect_field_name = "redirect_to"

    def get(self, request, competition_id):
        """Renders the member voting form for a competition.

        Args:
            request: The incoming HTTP request.
            competition_id: Primary key of the competition being voted on.

        Returns:
            HttpResponse: Rendered voting page or redirect to ``events``.
        """
        try:
            competition = Competition.objects.get(pk=competition_id)
            images = competition.images.all()
            image_index = []
            for image in images:
                image_index.append(image.id)
                
            for index, item in enumerate(image_index):
                print(str(index) + " " + str(item))
                
            if competition.type.selection_not_places:
                vote_options = VoteOption.objects.filter(active=True, judge_only=False, exclusive=False)
            else:
                vote_options = VoteOption.objects.filter(active=True, judge_only=False, exclusive=True)
            voted_options = set(
                Vote.objects.filter(voter=request.user.person.member, competition=competition).values_list('vote', flat=True)
            )
            context = {
                'competition': competition,
                'voter': request.user.person,
                'images': images,
                'image_index': image_index,
                'vote_options': vote_options,
                'voted_options': voted_options,
                'voting': True
            }
            return render(request, 'main/member_voting.html', context)
        except Competition.DoesNotExist:
            return redirect('events')

    def post(self, request, competition_id):
        """Records submitted member votes for a competition.

        Args:
            request: The incoming HTTP POST request containing vote selections.
            competition_id: Primary key of the competition being voted on.

        Returns:
            HttpResponseRedirect: Redirect to the event page or events list.
        """
        try:
            competition = Competition.objects.get(pk=competition_id)
            check = None
            for vote_option_id, image_id in request.POST.items():
                # first item passed is middleware token so ignore it
                if vote_option_id != "csrfmiddlewaretoken":
                    # Get vote option from ID
                    vo = VoteOption.objects.get(id = vote_option_id)
                    if image_id.isdigit() and vote_option_id.isdigit():
                        # Make sure member hasn't voted in this comp already
                        check = Vote.objects.filter(competition = competition,
                                            voter = request.user.person.member,
                                            vote__id = vote_option_id)
                        if check and vo.exclusive:
                            messages.error(request, "You already voted in this competition")
                            return redirect('events')
                        else:
                            # All good so create votes
                            vote_option = VoteOption.objects.get(pk=vote_option_id)
                            if not vote_option.judge_only:
                                vote = Vote.objects.update_or_create(
                                    voter=request.user.person.member,
                                    competition=competition,
                                    image_id=image_id,
                                    vote=vote_option,
                                )   
                        check = None
            messages.success(request, "Votes lodged")
            return redirect('event', pk=competition.event.id )
        except (Competition.DoesNotExist, VoteOption.DoesNotExist):
            return redirect('events_now', year=timezone.now().year )

class PrintVotingView(LoginRequiredMixin, View):
    """Allows logged-in members to submit print votes for active competitions."""

    login_url = "accounts/login/"

    def get(self, request):
        """Renders print voting forms for currently active print competitions.

        Args:
            request: The incoming HTTP request.

        Returns:
            HttpResponse: Rendered print voting form template.
        """
        now = timezone.now()

        competitions = Competition.objects.filter(
            event__starts__lte=now,
            event__ends__gte=now,
            type__type__icontains = "print"
            )

        voter = request.user.person.member  

        forms = []
        for comp in competitions:
            already_voted = PrintVote.objects.filter(
                competition=comp,
                voter=voter
            ).exists()

            if not already_voted:
                form = PrintVoteForm(initial={
                    "competition_id": comp.id,
                    "voter_id": voter.id,
                })
            else:
                form = None  # no form, user already voted

            forms.append({
                "competition": comp,
                "form": form,
                "already_voted": already_voted,
            })

        return render(
            request,
            "main/print_voting_form.html",
            {"forms": forms,
            "mode": "member",},
        )

    def post(self, request):
        """Validates and saves a member's print vote ballot.

        Args:
            request: The incoming HTTP POST request with ballot data.

        Returns:
            HttpResponse: Redirect on valid submission or re-rendered GET view.
        """
        form = PrintVoteForm(
            request.POST,
            require_voter=True
        )

        if form.is_valid():
            PrintVote.objects.create(
                competition_id=form.cleaned_data["competition_id"],
                voter_id=form.cleaned_data["voter_id"],
                first_place=form.cleaned_data["first_place"],
                second_place=form.cleaned_data["second_place"],
                third_place=form.cleaned_data["third_place"],
            )

            return redirect("print_voting")

        # If invalid, re-render page (usually with errors)
        return self.get(request)
    
class PrintPaperVotingView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """Allows authorized users to enter anonymous paper print votes."""

    permission_required = "main.add_printvote"

    def get(self, request):
        """Renders paper print voting forms for active print competitions.

        Args:
            request: The incoming HTTP request.

        Returns:
            HttpResponse: Rendered print voting form template in paper mode.
        """
        now = timezone.now()

        competitions = Competition.objects.filter(
            event__starts__lte=now,
            event__ends__gte=now,
            type__type__icontains = "print"
            )

        forms = []
        for comp in competitions:
            form = PrintVoteForm(initial={
                "competition_id": comp.id
            })
            
            forms.append({
                "competition": comp,
                "form": form,
            })

        return render(
            request,
            "main/print_voting_form.html",
            {"forms": forms,
            "mode": "paper",},
        )

    def post(self, request):
        """Validates and records a paper print vote without a voter record.

        Args:
            request: The incoming HTTP POST request with paper ballot data.

        Returns:
            HttpResponse: Redirect after saving or re-rendered GET view.
        """
        form = PrintVoteForm(
            request.POST,
            require_voter=False
        )

        if form.is_valid():
            PrintVote.objects.create(
                competition_id=form.cleaned_data["competition_id"],
                voter=None,
                first_place=form.cleaned_data["first_place"],
                second_place=form.cleaned_data["second_place"],
                third_place=form.cleaned_data["third_place"],
            )
            messages.success(request, "Paper vote recorded")
            return redirect("print_paper_voting")

        return self.get(request)

def user_has_comp_permission(user, comp_id=None):
    """Checks whether a user has permission to change the competition.

    Args:
        user: Django user instance to check.
        comp_id: id of the competition in question.

    Returns:
        bool: ``True`` if the user has ``main.change_competition`` or is in the extra_admins
        for the competition, else ``False``.
    """
    try:
        comp = Competition.objects.get(id = comp_id)
        if user.has_perm("main.change_competition"):   
            return True
        elif user.person in comp.extra_admins:
            return True
        else:
            return False
    except:
        if user.has_perm("main.change_competition"):   
            return True
        else:
            return False

def comp_permission_required(view_func):
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        comp_id = kwargs.get("comp_id") or kwargs.get("competition_id")
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login
            return redirect_to_login(request.get_full_path())
        if not user_has_comp_permission(request.user, comp_id):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)
    return _wrapped_view

def user_gallery_permission(user, gallery_pk):
    """Checks whether a user can manage images in a specific gallery.

    Args:
        user: Django user instance with an associated ``person``.
        gallery_pk: Primary key of the target ``Gallery``.

    Returns:
        bool: ``True`` if the user holds a qualifying role or is an extra viewer.
    """
    passes = False
    gallery = Gallery.objects.get(id = gallery_pk)
    posns = ''
    for pos in user.person.position.all():
        posns = posns + pos.position
    if "President" in posns or "Competition" in posns or "Webmaster" in posns:
        passes = True
    if user.person in gallery.extra_viewers.all():
        passes = True
    return passes

def votes_from_printvotes(competition):
    """Converts ``PrintVote`` ballots into ``Vote`` records and tallies votes.

    Args:
        competition: The ``Competition`` instance whose print votes are tallied.
    """
    ballots = PrintVote.objects.filter(competition=competition)

    for ballot in ballots:
        for option, number in [
            ("1st", ballot.first_place),
            ("2nd", ballot.second_place),
            ("3rd", ballot.third_place),
        ]:
            try:
                image = PrintImage.objects.get(
                    competition=competition,
                    number=number
                ).image

                Vote.objects.create(
                    vote=VoteOption.objects.get(option=option),
                    image=image,
                    competition=competition,
                    voter=ballot.voter,
                )
            except PrintImage.DoesNotExist:
                continue

    count_votes(competition=competition)

def print_vote_tally_view(request, competition_id):
    """Tallies print votes for a competition and redirects to competition night.

    Args:
        request: The incoming HTTP request.
        competition_id: Primary key of the competition to tally.

    Returns:
        HttpResponseRedirect: Redirect to the ``compnight`` view.
    """
    competition = get_object_or_404(Competition, id=competition_id)

    votes_from_printvotes(competition)

    messages.success(request, "Print votes tallied successfully")
    return redirect("compnight")

def count_votes(competition):
    """Calculates member vote points and creates placement awards for top images.

    Args:
        competition: The ``Competition`` instance whose member votes are counted.
    """

    # Only count the votes if the competition type has member voting
    n = 0
    for awrdrs in competition.type.awarders.all():
        if awrdrs.members:
            n += 1

    if n == 0:
        return

    # Get all the images for the given competition
    images = competition.images.all()

    # Calculate total points for each image in the competition
    image_points = {}
    for image in images:
        total_points = image.vote_set.filter(competition = competition).aggregate(total_points=Sum('vote__points'))['total_points'] or 0
        three_point_count = image.vote_set.filter(vote__points=3).count() or 0
        image_points[image] = (total_points, three_point_count)
    
    # Sort images based on total points and 3 point count in descending order
    sorted_images = sorted(image_points.items(), key=lambda x: (x[1][0], x[1][1]), reverse=True)
    
    # Initialize variables to keep track of positions and tied counts
    positions = {}
    current_position = 1
    tied_count = 0
    previous_votes = None
    previous_scores = 0
       
    # Iterate through sorted items to assign positions
    for index, (image, scores) in enumerate(sorted_images):
        total_points, three_point_count = scores
        if total_points > 0:
            if scores != previous_scores:
                # If the current scores are different from the previous one,
                # update the current position and reset tied count
                current_position += tied_count
                tied_count = 0
            if current_position <= 6:
                # Assign position to the image
                positions[image] = current_position
            tied_count += 1
            previous_scores = scores
                
        # Assign awards to the top 6 scoring images
        # Create an Award instance for the images with positions
    for image, position in positions.items():
        if position == 1:
            awardtype = AwardType.objects.get(name = "1st place")
            award = Award.objects.create(image=image, type=awardtype, competition=competition)
        elif position == 2:
            awardtype = AwardType.objects.get(name = "2nd place")
            award = Award.objects.create(image=image, type=awardtype, competition=competition)
        elif position == 3:
            awardtype = AwardType.objects.get(name = "3rd place")
            award = Award.objects.create(image=image, type=awardtype, competition=competition)
        elif position == 4:
            awardtype = AwardType.objects.get(name = "4th place")
            award = Award.objects.create(image=image, type=awardtype, competition=competition)
        elif position == 5:
            awardtype = AwardType.objects.get(name = "5th place")
            award = Award.objects.create(image=image, type=awardtype, competition=competition)
        elif position == 6:
            awardtype = AwardType.objects.get(name = "6th place")
            award = Award.objects.create(image=image, type=awardtype, competition=competition)
    return 

@login_required
@comp_permission_required
def count_up_votes(request, competition_id):
    """Counts member votes for a competition and redirects to its awards page.

    Args:
        request: The incoming HTTP request.
        competition_id: Primary key of the competition.

    Returns:
        HttpResponseRedirect: Redirect to ``competition_awards``.
    """
    competition = get_object_or_404(Competition, id=competition_id)
    count_votes(competition)
    url = reverse('competition_awards', kwargs={'pk': competition_id})
    return redirect(url)

@login_required
@comp_permission_required
def asign_print_votes(request, competition_id):
    """Associates print votes with competition images and tallies results.

    Intended to be run once all competition images have been added and voting
    has completed.

    Args:
        request: The incoming HTTP request.
        competition_id: Primary key of the competition.

    Returns:
        HttpResponseRedirect: Redirect to ``competition_awards``.
    """
    competition = get_object_or_404(Competition, id=competition_id)
    votes = PrintVote.objects.filter(competition = competition)
    for vote in votes:
        printimage = PrintImage.objects.filter(competition = competition,
                                          number = vote.number)
        vote.image = printimage.image
        vote.save()
    count_votes(competition)
    url = reverse('competition_awards', kwargs={'pk': competition_id})
    return redirect(url)

class JudgeNotesView(LoginRequiredMixin, TemplateView):
    """Displays judging notes and slideshow context for an event."""

    login_url = "accounts/login/"
    redirect_field_name = "next"
    template_name = 'main/judge_notes.html'

    def get_context_data(self, **kwargs):
        """Adds the event and judging blurb content to the template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary with ``event`` and ``blurb``.
        """
        context = super().get_context_data(**kwargs)
        event_id = self.kwargs.get('event_id')
        context['event'] = Event.objects.get(id = event_id)
        context['blurb'] = Blurb.objects.get(name = 'Judging').contents
        return context

class CompAwardsView(DetailView):
    """Displays awarded images, member awards, and judge awards for a competition."""

    model = Competition
    template_name = 'main/compgallery.html'

    def get_context_data(self, **kwargs):
        """Populates awarded images, member awards, and judge awards for a competition.

        Tallies member votes automatically if no member awards exist yet and the
        competition's judging period has closed.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary containing images and award lists.
        """
        context = super().get_context_data(**kwargs)
        context['images'] = Image.objects.filter(award__competition__id = self.kwargs['pk'],
                                                 award__type__display_award = True).distinct()
        # if no images don't try to count votes or get awards
        if not context['images']:
            return context
        context['member_awards'] = Award.objects.filter(competition__id = self.kwargs['pk'],
                                                        type__awarded_by__members = True
                                                        ).order_by('-type__points')
        '''if there are no member awards, count the votes and create the awards.'''

        if not context['member_awards']:
            '''check to make sure voting has closed.
            If it has closed count the votes, create the awards and add them to the context'''
            competition = context['competition']
            if competition.judging_closes < timezone.now():
                try:
                    count_votes(competition)
                    context['member_awards'] = Award.objects.filter(competition__id = self.kwargs['pk'],
                                                        type__awarded_by__members = True
                                                        ).order_by('-type__points')
                except:
                    pass            
        context['judge_awards'] = Award.objects.filter(competition__id = self.kwargs['pk'],
                                                        type__awarded_by__judge = True
                                                        ).order_by('-type__points')
        return context

class CompNightView(PermissionRequiredMixin, ListView):
    """Lists competitions for today's or the next upcoming event on competition night."""

    permission_required = "main.change_competition"
    model = Competition
    context_object_name = 'competitions'
    template_name = 'main/compnight.html'

    today = timezone.localdate()

    event = Event.objects.filter(
        starts__date=today,
        competition__isnull=False,
    ).order_by('starts').first()

    if not event:
        event = Event.objects.filter(
            starts__date__gt=today,
            competition__isnull=False,
        ).order_by('starts').first()

    queryset = Competition.objects.filter(
        event=event
    ).order_by('type__type') if event else Competition.objects.none()

class CompNightImagesView(PermissionRequiredMixin, DetailView):
    """Displays a slideshow of images for a competition night entry."""

    permission_required = "main.change_competition"
    model = Competition
    template_name = 'main/slideshow.html'

    def get_context_data(self, **kwargs):
        """Adds the companion competition for the event to the slideshow context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary including ``othercomp``.
        """
        context = super().get_context_data(**kwargs)
        event = context['competition'].event
        if "Set" in context['competition'].type.type:
            context['othercomp'] = Competition.objects.filter(event=event
                                                        ).filter(
                                                            Q(type__type__icontains="Open") &
                                                            Q(type__type__icontains="Digital")
                                                        ).first()
        else:
            context['othercomp'] = Competition.objects.filter(event = event,
                                                            type__type__icontains="Set Digital"
                                                            ).first()
        return context

class AllCompsSlideshow(PermissionRequiredMixin, DetailView):
    """Displays a combined slideshow across competitions for an event."""

    permission_required = "main.change_competition"
    model = Event
    template_name = 'main/all_slideshow.html'
    
class CompNightJudgesView(PermissionRequiredMixin, DetailView):
    """Displays a judging slideshow of images for a competition."""

    permission_required = "main.change_competition"
    model = Competition
    template_name = 'main/judge_slideshow.html'

class UploadPhotoView(LoginRequiredMixin, UpdateView):
    """Allows a logged-in user to upload or update a photo on an ``Image`` object."""

    login_url = "accounts/login/"
    redirect_field_name = "redirect_to"
    model = Image
    form_class = PhotoForm
    template_name = 'main/add_photo.html'
    
    def get_success_url(self):
        """Returns the profile URL for the image's author.

        Returns:
            str: Reverse URL for the author's profile view.
        """
        return reverse('profile', kwargs={'pk': self.object.author.id })

@login_required
def image_search(request):
    """Searches images by title and returns Select2-compatible JSON results.

    Args:
        request: The incoming HTTP request with optional ``q`` and ``competition``
            query parameters.

    Returns:
        JsonResponse: JSON payload containing up to 20 matching image options.
    """
    term = request.GET.get("q", "")
    competition_id = request.GET.get("competition")
    
    qs = Image.objects.all()
    
    # exclude already-added images if competition given
    if competition_id:
        qs = qs.exclude(pk__in=Image.objects.filter(
            competitions__pk=competition_id
        ).values_list("pk", flat=True))

    if term:
        qs = qs.filter(title__icontains=term)
    
    results = [
        {"id": img.pk, "text": f"{img.title} by {img.author}"}
        for img in qs[:20]  # limit results
    ]
    return JsonResponse({"results": results})

class AddImagesToCompetitionView(FormMixin, ListView):
    """Displays competition images and provides forms to add new or existing images."""

    model = Image
    template_name = 'main/add_images_to_comp.html'
    context_object_name = 'images'
    form_class = ImageForm

    def get_form_kwargs(self):
        """Passes competition ``pk``, source view, and gallery flag to ``ImageForm``.

        Returns:
            dict[str, Any]: Keyword arguments for ``ImageForm``.
        """
        kwargs = super().get_form_kwargs()
        kwargs['pk'] = self.kwargs.get('pk')
        kwargs['source_view'] = 'add_images'
        kwargs['gallery'] = False
        return kwargs
    
    def get_queryset(self):
        """Returns all images entered into the target competition ordered by ID.

        Returns:
            QuerySet[Image]: Competition images ordered by primary key.
        """
        competition = get_object_or_404(Competition, pk=self.kwargs.get('pk'))
        return competition.images.all().order_by('id')

    def get_context_data(self, **kwargs):
        """Adds competition and image upload/selection forms to template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary with competition and forms.
        """
        context = super().get_context_data(**kwargs)
        competition = get_object_or_404(Competition, pk=self.kwargs.get('pk'))
        context['competition'] = competition
        context['form'] = self.get_form()
        context['existing_form'] = ExistingImageForm()
        return context

    def post(self, request, *args, **kwargs):
        """Handles adding existing images or creating a new competition image.

        Args:
            request: The incoming HTTP POST request.
            *args: Positional view arguments.
            **kwargs: Keyword view arguments containing ``pk``.

        Returns:
            HttpResponse: Redirect on success or re-rendered template with errors.
        """
        self.object_list = self.get_queryset()

        if "existing_images" in request.POST:
            existing_form = ExistingImageForm(request.POST)
            if existing_form.is_valid():
                competition = get_object_or_404(Competition, pk=self.kwargs.get('pk'))
                for img in existing_form.cleaned_data['existing_images']:
                    competition.images.add(img)
                return redirect(self.get_success_url())
            else:
                return self.render_to_response(self.get_context_data(existing_form=existing_form))
        
        form = self.get_form()
        if form.is_valid():
            return self.form_valid(form)
        else:
            return self.form_invalid(form)

    def form_valid(self, form):
        """Saves a new image, attaches it to the competition, and creates a ``PrintImage``.

        Args:
            form: The validated ``ImageForm`` instance.

        Returns:
            HttpResponseRedirect: Redirect to the add-images view for the competition.
        """
        competition = get_object_or_404(Competition, pk=self.kwargs.get('pk'))
        image = form.save(commit=False)
        if "print" in competition.type.type.lower():
            image.print = True
        image.save()
        competition.images.add(image)
        # if it's a print image being added to a comp, create PrintImage object for voting
        # add numbers sequentially, a seperate form will be used to correct any chganges
        if image.print:
            max_number = (
                PrintImage.objects
                .filter(competition=competition)
                .aggregate(max_num=Max('number'))
            )['max_num'] or 0
            PrintImage.objects.create(
                competition = competition,
                number = max_number + 1,
                image = image
            )
        self.object = image
        return redirect(self.get_success_url())

    def get_success_url(self):
        """Returns the URL for adding more images to the same competition.

        Returns:
            str: Reverse URL for ``competition_add_images``.
        """
        return reverse('competition_add_images', kwargs={'pk': self.kwargs.get('pk')})

class PrintImageBulkEditView(View):
    """Allows bulk editing of ``PrintImage`` entries for a competition."""

    template_name = "main/printimage_edit.html"

    def get(self, request, pk):
        """Renders the bulk edit formset for print images in a competition.

        Args:
            request: The incoming HTTP request.
            pk: Primary key of the competition.

        Returns:
            HttpResponse: Rendered print image bulk edit template.
        """
        competition = get_object_or_404(Competition, id=pk)

        formset = PrintImageFormSet(
            queryset=PrintImage.objects
                .filter(competition=competition)
                .select_related('image', 'image__author')
                .order_by('number'),
            competition=competition
        )

        return render(request, self.template_name, {
            "competition": competition,
            "formset": formset,
        })

    def post(self, request, pk):
        """Validates and saves bulk updates to ``PrintImage`` entries.

        Args:
            request: The incoming HTTP POST request with formset data.
            pk: Primary key of the competition.

        Returns:
            HttpResponse: Redirect to ``compnight`` if valid, else re-rendered form.
        """
        competition = get_object_or_404(Competition, id=pk)

        formset = PrintImageFormSet(
            request.POST,
            queryset=PrintImage.objects
                .filter(competition=competition)
                .select_related('image'),
            competition = competition
        )
        print("FORMSET VALID:", formset.is_valid())
        print("FORMSET ERRORS:", formset.errors)
        print("NON FORM ERRORS:", formset.non_form_errors())
        
        if formset.is_valid():
            formset.save()
            messages.success(request, "Print images updated")
            return redirect("compnight")

        return render(request, self.template_name, {
            "competition": competition,
            "formset": formset,
        })


class JudgeAwardUpdateView(PermissionRequiredMixin, TemplateView):
    """Allows authorized users to assign, update, or remove judge awards."""

    template_name = 'main/award_entries.html'
    permission_required = "main.change_competition"
    
    def get_context_data(self, **kwargs):
        """Builds initial judge award formset data for all images in the competition.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary with ``formset`` and ``competition``.
        """
        context = super().get_context_data(**kwargs)
        competition_id = self.kwargs.get('pk')
        competition = Competition.objects.get(pk=competition_id)
        if 'formset' not in context:
            if "Prints" in competition.type.type:
                print_number_qs = (
                    PrintImage.objects
                    .filter(competition=competition, image=OuterRef("pk"))
                    .values("number")[:1]
                )
                images = (
                    Image.objects
                    .filter(competitions=competition)
                    .select_related("author")
                    .annotate(print_number=Subquery(print_number_qs))
                    .order_by(F("print_number").asc(nulls_last=True), "title", "id")
                )
            else:
                images = competition.images.all().order_by('title', 'id')
            formset_data = []
            for image in images:
                award = Award.objects.filter(image=image, 
                                            competition=competition,
                                            type__awarded_by__judge = True).first()
                initial = {
                    'title': image.title,
                    'author': f"{image.author.firstname} {image.author.surname}",
                    'image_id': image.id,
                    'competition_id': competition_id,
                    'award_type': award.type if award else None
                }
                formset_data.append(initial)
            formset = JudgeAwardFormSet(initial=formset_data)
            context['formset'] = formset
        context['competition'] = competition
        return context

    def post(self, request, *args, **kwargs):
        """Persists judge award changes submitted from the award formset.

        Args:
            request: The incoming HTTP POST request with award formset data.
            *args: Positional view arguments.
            **kwargs: Keyword view arguments containing ``pk``.

        Returns:
            HttpResponse: Redirect to competition awards or re-rendered invalid form.
        """
        competition_id = self.kwargs.get('pk')
        competition = Competition.objects.get(pk=competition_id)
        formset = JudgeAwardFormSet(request.POST, form_kwargs={'empty_permitted': False})
        if formset.is_valid():
            for form in formset:
                image_id = form.cleaned_data['image_id']
                award_type = form.cleaned_data['award_type']
                existing_award = None
                if award_type == None:
                # Delete existing award if it exists
                    awards = Award.objects.filter(
                                image_id=image_id,
                                competition=competition,
                                type__awarded_by__judge=True
                                )
                    for award in awards:
                        award.delete()
                else:
                    # Get existing award
                    existing_award = Award.objects.filter(
                    image_id=image_id,
                    competition=competition,
                    type__awarded_by__judge=True
                    ).first()
                    # remove any extra awards
                    if existing_award:
                        existing_award_id = existing_award.id
                    else:
                        existing_award_id = 0
                    awards = Award.objects.filter(
                                image_id=image_id,
                                competition=competition,
                                type__awarded_by__judge=True
                                ).exclude(
                                    id = existing_award_id
                                )
                    for award in awards:
                        award.delete()
                if existing_award:
                    # Update existing award
                    existing_award.type = award_type
                    existing_award.save()
                elif award_type:
                    # Create new award from the judge if there is not an existing award
                    Award.objects.create(
                        image_id=image_id,
                        competition=competition,
                        type=award_type
                    )
            # Redirect to a success URL
            return HttpResponseRedirect(reverse_lazy('competition_awards', kwargs={'pk': self.kwargs.get('pk')}))
        else:
            # If the formset is invalid, re-render the template with errors
            return self.render_to_response(self.get_context_data(formset=formset))

class MemberAwardUpdateView(PermissionRequiredMixin, TemplateView):
    """Allows authorized users to assign, update, or remove member awards."""

    template_name = 'main/award_entries.html'
    permission_required = "main.change_competition"
    
    def get_context_data(self, **kwargs):
        """Builds initial member award formset data for competition images.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary with ``formset`` and ``competition``.
        """
        context = super().get_context_data(**kwargs)
        competition_id = self.kwargs.get('pk')
        competition = Competition.objects.get(pk=competition_id)
        if 'formset' not in context:
            if "Prints" in competition.type.type:
                print_number_qs = (
                    PrintImage.objects
                    .filter(competition=competition, image=OuterRef("pk"))
                    .values("number")[:1]
                )
                images = (
                    Image.objects
                    .filter(competitions=competition)
                    .select_related("author")
                    .annotate(print_number=Subquery(print_number_qs))
                    .order_by(F("print_number").asc(nulls_last=True), "title", "id")
                )
            else:
                images = competition.images.all().order_by('title', 'id')
            formset_data = []
            for image in images:
                award = Award.objects.filter(image=image, 
                                            competition=competition,
                                            type__awarded_by__members = True).first()
                initial = {
                    'title': image.title,
                    'author': f"{image.author.firstname} {image.author.surname}",
                    'image_id': image.id,
                    'competition_id': competition_id,
                    'award_type': award.type if award else None
                }
                formset_data.append(initial)
            formset = MemberAwardFormSet(initial=formset_data)
            context['formset'] = formset
        context['competition'] = competition
        return context

    def post(self, request, *args, **kwargs):
        """Persists member award changes submitted from the award formset.

        Args:
            request: The incoming HTTP POST request with award formset data.
            *args: Positional view arguments.
            **kwargs: Keyword view arguments containing ``pk``.

        Returns:
            HttpResponse: Redirect to competition awards or re-rendered invalid form.
        """
        competition_id = self.kwargs.get('pk')
        competition = Competition.objects.get(pk=competition_id)
        formset = MemberAwardFormSet(request.POST, form_kwargs={'empty_permitted': False})
        if formset.is_valid():
            for form in formset:
                image_id = form.cleaned_data['image_id']
                award_type = form.cleaned_data['award_type']
                existing_award = None
                if award_type == None:
                # Delete existing award if it exists
                    Award.objects.filter(
                        image_id=image_id,
                        competition=competition,
                        type__awarded_by__members=True
                        ).delete()
                else:
                    # Get existing award
                    existing_award = Award.objects.filter(
                    image_id=image_id,
                    competition=competition,
                    type__awarded_by__members=True
                    ).first()
                if existing_award:
                    # Update existing award
                    existing_award.type = award_type
                    existing_award.save()
                elif award_type:
                    # Create new award from the judge if there is an award
                    Award.objects.create(
                        image_id=image_id,
                        competition=competition,
                        type=award_type
                    )
            # Redirect to a success URL
            return HttpResponseRedirect(reverse_lazy('competition_awards', kwargs={'pk': self.kwargs.get('pk')}))
        else:
            # If the formset is invalid, re-render the template with errors
            return self.render_to_response(self.get_context_data(formset=formset))

class CompetitionRankingView(View):
    """Allows ranking of Images to help decide entries in external competitions."""

    template_name = "main/comp_ranking.html"

    def get(self, request, pk):
        """Renders the formset for external competition submissions.

        Args:
            request: The incoming HTTP request.
            pk: Primary key of the competition.

        Returns:
            HttpResponse: Rendered print image bulk edit template.
        """
        competition = get_object_or_404(Competition, id=pk)
        user=self.request.user

        # Create ImageCompetitionRanking objects if they don't exist
        for image in competition.images.all():
            ImageCompetitionRanking.objects.get_or_create(
                competition=competition,
                user=user,
                image=image,
            )

        queryset = (
            ImageCompetitionRanking.objects
            .filter(competition=competition, user=user)
            .select_related('image', 'image__author', 'ranking')
            .order_by(F('ranking__rank').desc(nulls_last=True), 'image__author', 'image__title')
        )
        formset = CompRankingFormSet(queryset=queryset, competition=competition)

        comp_director = False
        posns = ""
        for pos in user.person.position.all():
            posns = posns + pos.position
            if any(role in posns for role in ["Competition"]):
                comp_director = True

        return render(request, self.template_name, {
            "competition": competition,
            "formset": formset,
            "comp_director": comp_director,
        })

    def post(self, request, pk):
        """Validates and saves bulk updates to ``ImageCompetitionRanking`` entries.

        Args:
            request: The incoming HTTP POST request with formset data.
            pk: Primary key of the competition.

        Returns:
            HttpResponse: Re-rendered form (sorted by updated ranking). 
        """
        competition = get_object_or_404(Competition, id=pk)
        user=self.request.user

        formset = CompRankingFormSet(
            request.POST,
            queryset=ImageCompetitionRanking.objects
                .filter(competition=competition, user=user)
                .select_related('image', 'image__author__member__person'),
            competition = competition
        )

        comp_director = False
        posns = ""
        for pos in user.person.position.all():
            posns = posns + pos.position
            if any(role in posns for role in ["Competition"]):
                comp_director = True
       
        if formset.is_valid():
        # Handle checked "Remove" (DELETE) boxes first
            for form in formset.deleted_forms:
                ranking_obj = form.instance
                if ranking_obj.pk:
                    if ranking_obj.image:
                        competition.images.remove(ranking_obj.image)
                    ranking_obj.delete()

            # Save remaining / updated rankings
            instances = formset.save(commit=False)
            for instance in instances:
                instance.competition = competition
                instance.user = user
                instance.save()
            formset.save_m2m()

            messages.success(request, "Image rankings updated")
            return redirect(request.path)

        return render(request, self.template_name, {
            "competition": competition,
            "formset": formset,
            "comp_director": comp_director,
        })

class CompetitionRankingSummaryView(View):
    """Displays all member rankings and comments for a competition."""

    template_name = "main/comp_ranking_summary.html"

    def get(self, request, pk):
        competition = get_object_or_404(Competition, id=pk)

        rankings = (
            ImageCompetitionRanking.objects
            .filter(competition=competition, image__in=competition.images.all())
            .select_related("image", "image__author", "user", "ranking")
            .order_by(
                F("ranking__rank").desc(nulls_last=True),
                "image__title",
                "user__person",
            )
        )

        # Optional per-image summary (average/count across users)
        image_summaries = (
            competition.images.all()
            .select_related("author")
            .annotate(
                avg_rank=Avg("imagecompetitionranking__ranking__rank", filter=models.Q(imagecompetitionranking__competition=competition)),
                vote_count=Count("imagecompetitionranking", filter=models.Q(imagecompetitionranking__competition=competition)),
            )
            .prefetch_related(
                Prefetch(
                    "imagecompetitionranking_set",
                    queryset=ImageCompetitionRanking.objects
                        .filter(competition=competition)
                        .select_related("user", "ranking")
                        .order_by("user__username"),
                    to_attr="comp_rankings",
                )
            )
            .order_by(F("avg_rank").desc(nulls_last=True), "title")
        )

        return render(request, self.template_name, {
            "competition": competition,
            "rankings": rankings,
            "image_summaries": image_summaries,
        })


class GalleryCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    """Creates a new ``Gallery`` associated with an event."""

    login_url = "accounts/login/"
    redirect_field_name = "/"
    model = Gallery
    form_class = GalleryAddForm
    template_name = 'main/gallery_create_form.html'
    success_message = "Gallery Added to Event"

    def get_initial(self):
        """Provides the parent event as initial form data.

        Returns:
            dict[str, Event]: Dictionary containing the initial ``event``.
        """
        event = Event.objects.get(id=self.kwargs['pk'])
        return {'event': event }
    
    def get_success_url(self):
        """Returns the URL for the parent event detail page.

        Returns:
            str: Lazy reverse URL for the associated event.
        """
        # Redirect to the EventDetailView for the event associated with the gallery
        return reverse_lazy('event', kwargs={'pk': self.kwargs['pk']})
    
    def get_context_data(self, **kwargs):
        """Adds the parent event instance to the template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary including ``event``.
        """
        context = super().get_context_data(**kwargs)
        context['event'] = Event.objects.get(id=self.kwargs['pk'])
        return context
    
    def form_valid(self, form):
        """Assigns the parent event to the new gallery before saving.

        Args:
            form: The validated ``GalleryAddForm`` instance.

        Returns:
            HttpResponse: Redirect response from ``super().form_valid(form)``.
        """
        event = Event.objects.get(id=self.kwargs['pk'])
        form.instance.event = event  # save the event to the gallery
        return super().form_valid(form)

class AddToGalleryView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    """Uploads an ``Image`` directly into an event gallery without competition rules."""

    login_url = "accounts/login/"
    redirect_field_name = "/"
    model = Image  
    form_class = ImageForm
    template_name = 'main/gallery_upload_form.html'
    success_message = "Image Uploaded to Gallery"

    def get_initial(self):
        """Provides initial gallery and author values for the upload form.

        Returns:
            dict[str, Any]: Initial values for ``gallery`` and ``author``.
        """
        gallery = Gallery.objects.get(id=self.kwargs['pk'])
        author = Person.objects.get(user=self.request.user)
        return {'gallery': gallery, 'author': author }
    
    def get_form_kwargs(self):
        """Passes gallery ``pk``, source view, and gallery flag to ``ImageForm``.

        Returns:
            dict[str, Any]: Keyword arguments for ``ImageForm``.
        """
        kwargs = super(AddToGalleryView, self).get_form_kwargs()
        kwargs['pk'] = self.kwargs.get('pk')  # to pass id to form
        kwargs['source_view'] = 'enter_competition'  # Indicate the source view
        kwargs['gallery'] = True
        return kwargs
    
    def get_success_url(self):
        """Returns the detail URL of the event owning the gallery.

        Returns:
            str: Lazy reverse URL for the gallery's parent event.
        """
        # Redirect to the EventDetailView for the event associated with the gallery
        event = Gallery.objects.get(id=self.kwargs['pk']).event
        return reverse_lazy('event', kwargs={'pk': event.id })
    
    # Validation of photo done in the form
    def form_valid(self, form):
        """Saves the uploaded image and associates it with the target gallery.

        Args:
            form: The validated ``ImageForm`` instance.

        Returns:
            HttpResponse: Redirect response from ``super().form_valid(form)``.
        """
        # Get gallery so we can add the image to it
        gallery = Gallery.objects.get(id=self.kwargs['pk'])
        image = form.save()
        image.galleries.add(gallery)
        return super().form_valid(form)
    
    def get_context_data(self, **kwargs):
        """Adds the target gallery instance to the template context.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary including ``gallery``.
        """
        context = super().get_context_data(**kwargs)
        context['gallery'] = Gallery.objects.get(id=self.kwargs['pk'])
        return context

@login_required
def copy_to_gallery(request, in_gallery_pk):
    """Copies, moves, or deletes selected images from a source gallery.

    Args:
        request: The incoming HTTP request.
        in_gallery_pk: Primary key of the source ``Gallery``.

    Returns:
        HttpResponse: Rendered selection form or redirect to the event page.
    """
    @user_passes_test(lambda user: user_gallery_permission(user, in_gallery_pk))
    def inner_copy_to_gallery(request, in_gallery_pk):
        """Executes gallery image copy, move, or delete actions for authorized users.

        Args:
            request: The incoming HTTP request.
            in_gallery_pk: Primary key of the source ``Gallery``.

        Returns:
            HttpResponse: Rendered selection form or redirect to the event page.
        """
        in_gallery = Gallery.objects.get(id=in_gallery_pk)
        images = in_gallery.images.all().order_by('author')

        if request.method == 'POST':
            form = GallerySelectionForm(images=images, data=request.POST)
            action = request.POST.get('action')

            if form.is_valid():
                selected_images = form.cleaned_data['images']
                try:
                    out_gallery = form.cleaned_data.get('out_gallery')
                except:
                    out_gallery = None

                if action == 'copy':
                    if not out_gallery:
                        messages.error(request, f'No gallery selected.')
                        return render(request, 'main/select_gallery_images.html', {
                            'form': form,
                            'in_gallery': in_gallery,
                            'images': images,
                        })
                    for image in selected_images:
                        if image not in out_gallery.images.all():
                            out_gallery.images.add(image)
                    messages.success(request, f'Copied images to gallery "{out_gallery.name}".')

                elif action == 'move':
                    if not out_gallery:
                        messages.error(request, f'No gallery selected.')
                        return render(request, 'main/select_gallery_images.html', {
                            'form': form,
                            'in_gallery': in_gallery,
                            'images': images,
                        })
                    for image in selected_images:
                        if image not in out_gallery.images.all():
                            out_gallery.images.add(image)
                            in_gallery.images.remove(image)
                    messages.success(request, f'Moved images to gallery "{out_gallery.name}".')

                elif action == 'delete':
                    for image in selected_images:
                        in_gallery.images.remove(image)
                    messages.success(request, 'Deleted selected images from the gallery.')
                    
                return redirect('event', in_gallery.event.id)
        else:
            form = GallerySelectionForm(images, initial={'images': images})

        return render(request, 'main/select_gallery_images.html', {
            'form': form,
            'in_gallery': in_gallery,
            'images': images,
        })

    return inner_copy_to_gallery(request, in_gallery_pk)

class NewsletterCreateView(PermissionRequiredMixin, CreateView):
    """Creates a new club newsletter."""

    model = Newsletter
    permission_required = "main.add_newsletter"
    form_class = NewsletterForm
    template_name = 'main/newsletter_form.html'
    
    def get_success_url(self):
        """Returns the newsletters URL for the newly created issue's year.

        Returns:
            str: Lazy reverse URL for ``news`` in the issue year.
        """
        # Redirect to the Newsletter page for the year of the created newsletter
        return reverse_lazy('news', kwargs={'year': self.object.issue_date.year})
    
class NewsletterUpdateView(PermissionRequiredMixin, UpdateView):
    """Updates an existing club newsletter."""

    model = Newsletter
    permission_required = "main.change_newsletter"
    form_class = NewsletterForm
    template_name = 'main/newsletter_form.html'
    
    def get_success_url(self):
        """Returns the newsletters URL for the updated issue's year.

        Returns:
            str: Lazy reverse URL for ``news`` in the issue year.
        """
        # Redirect to the Newsletter page for the year of the created newsletter
        return reverse_lazy('news', kwargs={'year': self.object.issue_date.year})


def add_member(request):
    """Creates ``User``, ``Person``, and ``Member`` records from combined forms.

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: Redirect to the members list after valid POST, or rendered
            member creation form.
    """
    if request.method == "POST":
        uform = UserForm(request.POST, instance=User())
        pform = PersonForm(request.POST, instance=Person())
        mform = MemberForm(request.POST, instance=Member())
        if uform.is_valid() and pform.is_valid() and mform.is_valid():
            new_user = uform.save(commit=False)
            new_user.username = uform.cleaned_data['first_name'] + "_" + uform.cleaned_data['last_name']
            new_user = uform.save()
            new_person = pform.save(commit=False)
            new_person.user = new_user
            new_person.firstname = new_user.first_name
            new_person.surname = new_user.last_name
            new_person.save()
            new_member = mform.save(commit=False)
            new_member.person = new_person
            new_member.joined = timezone.now()
            new_member.save()
        return HttpResponseRedirect(reverse_lazy('members'))
    else:
        uform = UserForm(instance=User())
        pform = PersonForm(instance=Person())
        mform = MemberForm(instance=Member())
    context = {'user_form': uform, 'person_form': pform, 'member_form': mform}
    return render(request, 'main/add_member.html', context)

class AnnualTotalsView(PermissionRequiredMixin, ListView):
    """Lists competition entrants and annual award/entry point totals by year."""

    permission_required = "main.change_competition"
    model = Person
    template_name = 'main/totals.html'
    
    def get_year(self):
        """Returns the target year from URL kwargs or defaults to the current year.

        Returns:
            int: Year for which annual point totals are calculated.
        """
        try:
            year = self.kwargs["year"]
        except:
            year = timezone.now().year
        return year
    
    def get_context_data(self, **kwargs):
        """Computes annual competition and award point totals per person.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary containing yearly point breakdowns.
        """
        context = super().get_context_data(**kwargs)
        year = self.get_year()
        if Award.objects.filter(competition__event__starts__year=year -1):
            context['previous_year'] = year - 1
        if Award.objects.filter(competition__event__starts__year=year +1):
            context['next_year'] = year + 1
        context['year'] = year

        # Assuming AwardType objects have unique names
        comp_types = CompetitionType.objects.filter(contributes_to_annual = True,
                                                    active = True)
        context['comp_types'] = comp_types
        # Get all people (Members only inlcudes current members and this needs to work for all
        # previous years too)
        members = Person.objects.all()

        # Initialize a dictionary to store points totals for each person
        points_totals = {}
        
        keyword_display_names = { 'print' : 'Print Award', 
                    'digital' : 'Digital Award',
                    'set' : 'Set Subject Award',
                    'mono' : 'Open Mono Award',
                    'colour' : 'Open Colour Award' }
        
        context['keyword_display_names'] = keyword_display_names
        
        # Iterate over members
        for member in members:
            member_points = {}
            combined_award_totals = {display_name: 0 for display_name in keyword_display_names.values()}

            for comp_type in comp_types:    
                award_points = Award.objects.filter(
                    image__author=member,
                    competition__type=comp_type,
                    competition__type__contributes_to_annual=True,
                    competition__event__starts__year=year
                ).aggregate(total_points=Sum('type__points'))['total_points'] or 0
        
                entry_points = Image.objects.filter(
                    author=member,
                    competitions__type=comp_type,
                    competitions__type__contributes_to_annual=True,
                    competitions__event__starts__year=year,
                    competitions__event__starts__lt = timezone.now()
                ).count()
        
                member_points[comp_type.type] = award_points + entry_points
        
            for keyword, display_name in keyword_display_names.items():
                combined_award_points = Award.objects.filter(
                    image__author=member,
                    competition__type__type__icontains=keyword,
                    competition__type__contributes_to_annual=True,
                    competition__event__starts__year=year
                ).aggregate(total_points=Sum('type__points'))['total_points'] or 0
        
                combined_entry_points = Image.objects.filter(
                    author=member,
                    competitions__type__type__icontains=keyword,
                    competitions__type__contributes_to_annual=True,
                    competitions__event__starts__year=year,
                    competitions__event__starts__lt = timezone.now()
                ).count()
        
                combined_award_totals[display_name] = combined_award_points + combined_entry_points
        
            grand_total = sum(member_points.values())
        
            points_totals[member] = {
                'points': member_points,
                'combined_awards': combined_award_totals,
                'grand_total': grand_total
            }
        
            if grand_total > 0:
                context['points_totals'] = points_totals
 
        # Now points_totals dictionary contains points totals for each member 
        return context

@login_required
def eoy_competition(request):
    """Allows a member to select or update their digital End of Year entries.

    Selects between mono and colour End of Year digital competitions based on
    the request path.

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: Rendered EoY selection page or redirect to event detail.
    """
    current_year = timezone.now().year
    if "mono" in request.path:
        user_images = Image.objects.filter(
            author=request.user.person,
            competitions__event__starts__year=current_year,
            competitions__type__type__in=['Open Mono Digital', 'Set Digital']
        ).distinct()
        end_of_year_competition = Competition.objects.get(event__starts__year=current_year,
                                                          type__type="End of Year - Mono Digital")
    else:
        user_images = Image.objects.filter(
            author=request.user.person,
            competitions__event__starts__year=current_year,
            competitions__type__type__in=['Open Colour Digital', 'Set Digital']
        ).distinct()
        end_of_year_competition = Competition.objects.get(event__starts__year=current_year,
                                                          type__type="End of Year - Colour Digital")

    # Get the images already selected for the competition
    selected_images = end_of_year_competition.images.filter(author=request.user.person)
    selected_image_ids = selected_images.values_list('id', flat=True)

    if request.method == 'POST':
        form = ImageSelectionForm(user_images=user_images, user=request.user, competition=end_of_year_competition, data=request.POST)
        if form.is_valid():
            new_selected_images = form.cleaned_data['images']
            # Remove deselected
            for image in selected_images:
                if image not in new_selected_images:
                    end_of_year_competition.images.remove(image)
            
            # Add newly selected images
            for image in new_selected_images:
                if image not in selected_images:
                    end_of_year_competition.images.add(image)
            messages.success(request, 'Your images have been successfully updated for the EoY competition')
            return redirect('event', end_of_year_competition.event.id)
    else:
        form = ImageSelectionForm(user_images, initial={'images': selected_images})

    return render(request, 'main/select_eoy_images.html', {
        'form': form,
        'competition': end_of_year_competition,
        'user_images': user_images,
        'selected_images': selected_images,  # Pass selected_images to the template
        'selected_image_ids': list(selected_image_ids)
    })

@login_required
@comp_permission_required
def eoy_competition_prints(request):
    """Allows authorized users to select print entries for the End of Year competition.

    Selects between mono and colour End of Year print competitions based on the
    request path.

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: Rendered EoY print selection page or redirect to event detail.
    """
    current_year = timezone.now().year
    if "mono" in request.path:
        user_images = Image.objects.filter(
            competitions__event__starts__year=current_year,
            competitions__type__type__in=['Open Mono Prints', 'Set Prints']
        ).distinct()
        end_of_year_competition = Competition.objects.get(event__starts__year=current_year,
                                                          type__type="End of Year - Mono Prints")
    else:
        user_images = Image.objects.filter(
            competitions__event__starts__year=current_year,
            competitions__type__type__in=['Open Colour Prints', 'Set Prints']
        ).distinct()
        end_of_year_competition = Competition.objects.get(event__starts__year=current_year,
                                                          type__type="End of Year - Colour Prints")

    # Get the images already selected for the competition
    selected_images = end_of_year_competition.images.all()
    selected_image_ids = selected_images.values_list('id', flat=True)

    if request.method == 'POST':
        form = EoyPrintSelectionForm(user_images=user_images, user=request.user, competition=end_of_year_competition, data=request.POST)
        if form.is_valid():
            new_selected_images = form.cleaned_data['images']
            # Remove deselected
            for image in selected_images:
                if image not in new_selected_images:
                    end_of_year_competition.images.remove(image)
            
            # Add newly selected images
            for image in new_selected_images:
                if image not in selected_images:
                    end_of_year_competition.images.add(image)
            messages.success(request, 'The images have been successfully updated for the EoY competition')
            return redirect('event', end_of_year_competition.event.id)
    else:
        form = ImageSelectionForm(user_images, initial={'images': selected_images})

    return render(request, 'main/select_eoy_prints.html', {
        'form': form,
        'competition': end_of_year_competition,
        'user_images': user_images,
        'selected_images': selected_images,  # Pass selected_images to the template
        'selected_image_ids': list(selected_image_ids)
    })

@login_required
@comp_permission_required
def eoy_competition_labels(request):
    """Renders printable labels for images entered in the End of Year print competition.

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: Rendered EoY labels template.
    """
    current_year = timezone.now().year
    if "mono" in request.path:
        end_of_year_competition = Competition.objects.get(event__starts__year=current_year,
                                                          type__type="End of Year - Mono Prints")
        images = Image.objects.filter(
            competitions=end_of_year_competition,
            ).distinct()
        
    else:
        end_of_year_competition = Competition.objects.get(event__starts__year=current_year,
                                                          type__type="End of Year - Colour Prints")
        images = Image.objects.filter(
            competitions=end_of_year_competition,
            ).distinct()
       
        
    return render(request, 'main/eoy_labels.html', {
        'competition': end_of_year_competition,
        'images': images,
    })

class ResourcesView(ListView):
    """Lists downloadable resources filtered by membership, group, and position."""

    model = Resource
    template_name = 'main/resources.html'

    def get_context_data(self, **kwargs):
        """Filters available resources by visibility, membership, role, and position.

        Args:
            **kwargs: Additional keyword arguments passed to the view context.

        Returns:
            dict[str, Any]: Context dictionary with categorized resource querysets.
        """
        context = super().get_context_data(**kwargs)
        if self.request.user.person.member.current:
            context['member'] = True
        if self.request.user.groups.name == 'Committee':
            context['committee'] = True
        context['positions'] = self.request.user.person.position.all()

        query = Q()
        for pos in self.request.user.person.position.all():
            query |= Q(positions=pos)

        context['public_resources'] = Resource.objects.filter(visibility = 'P'
                                                                ).filter(
                                                                    Q(file__isnull=False) & ~Q(file='')
                                                                ).order_by('group__order')

        context['member_resources'] = Resource.objects.filter(visibility = 'M'
                                                                ).filter(
                                                                    Q(file__isnull=False) & ~Q(file='')
                                                                ).order_by('group__order')
        context['committee_resources'] = Resource.objects.filter(visibility = 'C'
                                                                ).filter(
                                                                    Q(file__isnull=False) & ~Q(file='')
                                                                ).order_by('group__order')
        all_position_resources = Resource.objects.filter(visibility = 'N'
                                                                ).filter(
                                                                    Q(file__isnull=False) & ~Q(file='')
                                                                ).order_by('group__order')
        context['position_resources'] = all_position_resources.filter(query).order_by('group__order')
        return context
    
def download_resource(request, resource_id):
    """Serves a resource file as an attachment download.

    Args:
        request: The incoming HTTP request.
        resource_id: Primary key of the ``Resource`` to download.

    Returns:
        FileResponse: File download response with attachment headers.
    """
    resource = get_object_or_404(Resource, pk=resource_id)
    file_path = resource.file.path
    file_name = resource.file.name.split('/')[-1] 
    response = FileResponse(open(file_path, 'rb'))
    response['Content-Type'] = 'application/octet-stream'
    response['Content-Disposition'] = f'attachment; filename="{file_name}"'
    return response