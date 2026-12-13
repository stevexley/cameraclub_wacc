import io
import re 
import nltk
import cv2
import os
from zipfile import ZipFile
import numpy as np
import PIL
from PIL.ExifTags import TAGS
from nltk.corpus import stopwords
from itertools import chain
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .models import Event, Competition, CompetitionType, Award, Image, Rule, Gallery
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.http import HttpResponse, FileResponse
from django.contrib import messages
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.text import slugify
from django.conf import settings
from django.contrib.auth.decorators import permission_required

def setTitleCase(title, max_caps_len=5):
    """Converts a string to title case while preserving stopwords and short ALL CAPS tokens.

    Preserves short ALL CAPS words/acronyms (2 to ``max_caps_len`` letters) and
    keeps subsequent English stopwords from NLTK lowercase unless they qualify
    as ALL CAPS. If the entire title consists of ALL CAPS tokens, normal title
    casing is applied instead so full-caps titles are normalized. Handles
    hyphenated words and collapses or safely skips extra spaces.

    Args:
        title: The input string to format.
        max_caps_len: Maximum number of letters for a token to be treated as an
            ALL CAPS acronym/emphasis word rather than part of a full-caps
            title. Defaults to 5.

    Returns:
        str: The formatted title-cased string.
    """
    if not title or not title.strip():
        return ""

    exceptions = set(stopwords.words('english'))
    tokens = [token for token in title.split(' ') if token]

    def _is_caps_token(part):
        letters = [ch for ch in part if ch.isalpha()]
        return 2 <= len(letters) <= max_caps_len and part.isupper()

    def _format_part(part, is_first_word, is_first_hyphen_part):
        if _is_caps_token(part):
            return part

        lower_part = part.lower()
        if not is_first_word and is_first_hyphen_part and lower_part in exceptions:
            return lower_part
        return lower_part.capitalize()

    def _format_token(token, is_first_word):
        if '-' in token:
            parts = token.split('-')
            return '-'.join(
                _format_part(part, is_first_word, idx == 0)
                for idx, part in enumerate(parts)
            )
        return _format_part(token, is_first_word, True)

    # If every token in the title is an ALL CAPS token, normalize the whole title
    if all(_is_caps_token(token) for token in tokens):
        formatted = []
        for idx, token in enumerate(tokens):
            if '-' in token:
                parts = token.split('-')
                formatted.append('-'.join(
                    part.lower() if (idx > 0 and p_idx == 0 and part.lower() in exceptions)
                    else part.lower().capitalize()
                    for p_idx, part in enumerate(parts)
                ))
            else:
                lower_tok = token.lower()
                if idx > 0 and lower_tok in exceptions:
                    formatted.append(lower_tok)
                else:
                    formatted.append(lower_tok.capitalize())
        return " ".join(formatted)

    return " ".join(
        _format_token(token, idx == 0)
        for idx, token in enumerate(tokens)
    )

def photo2img(photo):
    """Converts an uploaded or disk-backed photo file into an OpenCV BGR image.

    Args:
        photo: An ``InMemoryUploadedFile`` or a file object with a ``path`` attribute.

    Returns:
        numpy.ndarray: Image array in OpenCV BGR format.
    """
    # Check if the uploaded file is in-memory (InMemoryUploadedFile)
    if isinstance(photo, InMemoryUploadedFile):
        # Read the in-memory file and convert it to a format OpenCV can handle
        image_data = photo.read()
        photo.seek(0)
        image = Image.open(io.BytesIO(image_data))

        # Convert the PIL image to an OpenCV image (numpy array)
        img = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
    else:
        # Handle the case where 'photo' is a file stored on disk (has a 'path' attribute)
        img = cv2.imread(photo.path)
    return img
        
def checkWidth(photo):
    """Checks whether a photo's width is at most 1920 pixels.

    Args:
        photo: An ``InMemoryUploadedFile`` or file object with a ``path`` attribute.

    Returns:
        bool: ``True`` if width is 1920 pixels or less, otherwise ``False``.
    """
    img = photo2img(photo)
    hgt, wid, chan = img.shape
    if wid <= 1920:
        return True
    else:
        return False
    
def checkHeight(photo):
    """Checks whether a photo's height is at most 1200 pixels.

    Args:
        photo: An ``InMemoryUploadedFile`` or file object with a ``path`` attribute.

    Returns:
        bool: ``True`` if height is 1200 pixels or less, otherwise ``False``.
    """
    img = photo2img(photo)
    hgt, wid, chan = img.shape
    if hgt <= 1200:
        return True
    else:
        return False
    
def checkOneEntry(author, competition):
    """Checks whether an author has not yet entered an image in a competition.

    Args:
        author: The ``Person`` instance submitting an entry.
        competition: The ``Competition`` instance to check against.

    Returns:
        bool: ``True`` if the author has no existing entries in the competition,
            otherwise ``False``.
    """
    for entry in competition.images.all():
        if entry.author == author:
            return False
    return True

def checkMono(photo, unique_colors_threshold=64):
    """Checks whether a photo qualifies as monochrome based on unique grayscale values.

    Args:
        photo: An ``InMemoryUploadedFile`` or file object with a ``path`` attribute.
        unique_colors_threshold: Maximum number of unique grayscale intensities
            allowed. Defaults to 64.

    Returns:
        bool: ``True`` if unique grayscale values do not exceed the threshold,
            otherwise ``False``.
    """
    try:
        # Read the image
        img = photo2img(photo)

        # Convert the image to grayscale
        gray_img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        # Calculate the number of unique colors in the image
        unique_colors = len(np.unique(gray_img))

        # Compare the number of unique colors to the threshold
        if unique_colors <= unique_colors_threshold:
            return True
        else:
            return False
    except Exception as e:
        print(f"Error: {e}")
        return False

def get_exif_data(image_path):
       """Extracts decoded EXIF metadata tags from an image file.

       Args:
           image_path: File path or file-like object readable by ``PIL.Image.open``.

       Returns:
           dict[str, Any]: Mapping of human-readable EXIF tag names to their values.
       """
       img = PIL.Image.open(image_path)
       exif_data = img._getexif()
       exif = {}
       if exif_data:
           for tag, value in exif_data.items():
               tag_name = TAGS.get(tag, tag)
               exif[tag_name] = value
       return exif

# week_day is 0-6, 0=Monday
def nth_weekday(temp, nth_week, week_day):
    """Calculates the date of the nth occurrence of a weekday from a starting date.

    Args:
        temp: Tuple of ``(year, month, day)`` passed to ``datetime``.
        nth_week: 1-based occurrence index (e.g., 1 for first, 3 for third).
        week_day: Target day of the week where 0 is Monday and 6 is Sunday.

    Returns:
        datetime: The resulting ``datetime`` for the requested weekday occurrence.
    """
    temp = datetime(*temp)
    adj = (week_day - temp.weekday()) % 7
    temp += timedelta(days=adj)
    temp += timedelta(weeks=nth_week-1)
    return temp

@permission_required("main.change_event")   
def createwaccevents(request):
    """Creates standard workshop, competition, and dinner events for the next year.

    Generates Workshop Nights on the 1st Monday and Competition Nights on the
    3rd Monday of January through November, plus the Awards Dinner on the 1st
    Monday of December.

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: Confirmation message after creating all events.
    """
    year = datetime.now().year + 1
    for month in range (1,12):
        first_date = (year, month, 1)
        wkshop_date = nth_weekday(first_date, 1, 0)
        start_time = datetime.strptime("19:30 +0800", "%H:%M %z").time()
        end_time = datetime.strptime("21:30 +0800", "%H:%M %z").time()
        start_datetime = datetime.combine(wkshop_date, start_time)
        end_datetime = datetime.combine(wkshop_date, end_time)

        workshop = Event.objects.create(
            name = wkshop_date.strftime("%B") + " Workshop Night",
            starts = start_datetime,
            ends =  end_datetime
            )
        workshop.save()

        compdate = nth_weekday(first_date, 3, 0)
        start_datetime = datetime.combine(compdate, start_time)
        end_datetime = datetime.combine(compdate, end_time)

        compnight = Event.objects.create(
            name = compdate.strftime("%B") + " Competition Night",
            starts = start_datetime,
            ends =  end_datetime
            )
        compnight.save()

    month = 12

    first_date = (year, month, 1)
    compdate = nth_weekday(first_date, 1, 0)
    start_time = datetime.strptime("19:30 +0800", "%H:%M %z").time()
    end_time = datetime.strptime("21:30 +0800", "%H:%M %z").time()
    
    compnight = Event.objects.create(
            name = "Awards Dinner",
            starts = datetime.combine(compdate, start_time),
            ends = datetime.combine(compdate, end_time),
        )
    compnight.save()

    return HttpResponse("Events created successfully")

@permission_required("main.change_event")
def move_imported_events(request):
    """Moves imported competition events to the third Monday of each month.

    Corrects legacy imported competition events initially dated on the 1st of
    each month by shifting them to the 3rd Monday from 19:30 to 21:30 (+0800).

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: Confirmation message after updating event dates.
    """
    # from 2011 to 2022
    #for year in range(2011,2024):
    year = 2024
    for month in range(1,12):
        old_date = (year, month, 1)
        compdate = nth_weekday(old_date, 3, 0)
        start_time = datetime.strptime("19:30 +0800", "%H:%M %z").time()
        end_time = datetime.strptime("21:30 +0800", "%H:%M %z").time()
        start_datetime = datetime.combine(compdate, start_time)
        end_datetime = datetime.combine(compdate, end_time)
        events = Event.objects.filter(starts__year = year, starts__month = month, name__icontains = "Competition")
        events.update(starts=start_datetime, ends=end_datetime)
            
    return HttpResponse("Competition Dates Fixed")

@permission_required("main.change_event")
def move_comps_to_1st(request):
    """Sets all competition event dates to the 1st of their respective months.

    Aligns competition events with legacy Access database import conventions
    using 19:30 to 21:30 in the ``Australia/Perth`` timezone.

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: Confirmation message after resetting competition dates.
    """

    compevents = Event.objects.filter(name__icontains = "Competition")
    for event in compevents:
        year = event.starts.year
        month = event.starts.month
        starts = datetime(year, month, 1, 19, 30)
        starts = starts.replace(tzinfo=ZoneInfo("Australia/Perth"))
        ends = datetime(year, month, 1, 21, 30)
        ends = ends.replace(tzinfo=ZoneInfo("Australia/Perth"))
        events = Event.objects.filter(starts__year = year, starts__month = month, name__icontains = "Competition")
        events.update(starts=starts, ends=ends)
            
    return HttpResponse("Competition Dates Set to 1st")

def award_gold(request, comp_pk, image_pk):
    """Assigns a Gold judge's award to an image, replacing prior judge awards.

    Args:
        request: The incoming HTTP request.
        comp_pk: Primary key of the target ``Competition``.
        image_pk: Primary key of the target ``Image``.

    Returns:
        HttpResponse: Confirmation response indicating Gold was awarded.
    """
    awards = Award.objects.filter(
        image_id = image_pk,
        type__awarded_by__awarded_by = "judge's award",
        competition_id = comp_pk
    )
    if awards:
        for award in awards:
            award.delete()
    gold = Award.objects.create(
        image_id = image_pk,
        type_id = 1,
        competition_id = comp_pk
    )
    gold.save()
    return HttpResponse("Gold Awarded")

def award_gold_dist(request, comp_pk, image_pk):
    """Assigns a Gold Distinction judge's award to an image, replacing prior judge awards.

    Args:
        request: The incoming HTTP request.
        comp_pk: Primary key of the target ``Competition``.
        image_pk: Primary key of the target ``Image``.

    Returns:
        HttpResponse: Confirmation response indicating Gold Distinction was awarded.
    """
    awards = Award.objects.filter(
        image_id = image_pk,
        type__awarded_by__awarded_by = "judge's award",
        competition_id = comp_pk
    )
    if awards:
        for award in awards:
            award.delete()

    gold_dist = Award.objects.create(
        image_id = image_pk,
        type_id = 18,
        competition_id = comp_pk
    )
    gold_dist.save()
    return HttpResponse("Gold Distinction Awarded")

def award_silver(request, comp_pk, image_pk):
    """Assigns a Silver judge's award to an image, replacing prior judge awards.

    Args:
        request: The incoming HTTP request.
        comp_pk: Primary key of the target ``Competition``.
        image_pk: Primary key of the target ``Image``.

    Returns:
        HttpResponse: Confirmation response indicating Silver was awarded.
    """
    awards = Award.objects.filter(
        image_id = image_pk,
        type__awarded_by__awarded_by = "judge's award",
        competition_id = comp_pk
    )
    if awards:
        for award in awards:
            award.delete()
    silver = Award.objects.create(
        image_id = image_pk,
        type_id = 2,
        competition_id = comp_pk
    )
    silver.save()
    return HttpResponse("Silver Awarded")

def award_bronze(request, comp_pk, image_pk):
    """Assigns a Bronze judge's award to an image, replacing prior judge awards.

    Args:
        request: The incoming HTTP request.
        comp_pk: Primary key of the target ``Competition``.
        image_pk: Primary key of the target ``Image``.

    Returns:
        HttpResponse: Confirmation response indicating Bronze was awarded.
    """
    awards = Award.objects.filter(
        image_id = image_pk,
        type__awarded_by__awarded_by = "judge's award",
        competition_id = comp_pk
    )
    if awards:
        for award in awards:
            award.delete()
            
    bronze = Award.objects.create(
        image_id = image_pk,
        type_id = 3,
        competition_id = comp_pk
    )
    bronze.save()
    return HttpResponse("Bronze Awarded")

def award_merit(request, comp_pk, image_pk):
    """Assigns a Merit judge's award to an image, replacing prior judge awards.

    Args:
        request: The incoming HTTP request.
        comp_pk: Primary key of the target ``Competition``.
        image_pk: Primary key of the target ``Image``.

    Returns:
        HttpResponse: Confirmation response indicating Merit was awarded.
    """
    awards = Award.objects.filter(
        image_id = image_pk,
        type__awarded_by__awarded_by = "judge's award",
        competition_id = comp_pk
    )
    if awards:
        for award in awards:
            award.delete()
            
    merit = Award.objects.create(
        image_id = image_pk,
        type_id = 10,
        competition_id = comp_pk
    )
    merit.save()
    return HttpResponse("Merit Awarded")

def import_pics(request):
    """Matches ``Image`` records lacking a file with photos in ``PHOTOS_ROOT``.

    Scans ``settings.PHOTOS_ROOT`` for filenames containing both the image's
    lowercase title and ``firstname_surname``, attaching matched files and
    logging results to ``import.log``.

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: Confirmation response once matching completes.
    """
    images = Image.objects.filter(photo=None)
    directory = settings.PHOTOS_ROOT
    for img in images:
        title = img.title.lower()
        name = img.author.firstname.lower() + "_" + img.author.surname.lower()
        for pic in os.listdir(directory):
            FileName = os.fsdecode(pic)
            filename = FileName.lower()
            if title in filename:
                if name in filename:
                    img.photo = "photos/" + FileName
                    img.save()
                    with open('import.log', "a") as logfile:
                        logfile.write(FileName + " added to " + str(img))
                        logfile.write("\n")
                else:
                    with open('import.log', "a") as logfile:
                        logfile.write(filename + " does not match " + str(img.author))
                        logfile.write("\n")
    return HttpResponse("Imported Pics")
                    
def cleanup_photos(request):
    """Resets empty-string ``photo`` fields on ``Image`` records to ``None``.

    Args:
        request: The incoming HTTP request.
    """
    images = Image.objects.filter(photo = '')
    for img in images:
        img.photo = None
        img.save()

def zip_comp_images(request, comp_pk):
    """Bundles all photos from a competition into a downloadable ZIP archive.

    Formats filenames for WAPF/PrintWest events using mono/colour prefixes,
    and slugified author and title names for standard competitions.

    Args:
        request: The incoming HTTP request.
        comp_pk: Primary key of the target ``Competition``.

    Returns:
        FileResponse: Downloadable ZIP file response containing competition photos.
    """
    comp = Competition.objects.get(id=comp_pk)
    images = Image.objects.filter(competitions=comp, photo__isnull=False).distinct()

    zip_buffer = io.BytesIO()
    zipname = f"WACC_download_{timezone.now().strftime('%Y%m%d_%H%M%S')}.zip"

    with ZipFile(zip_buffer, 'w') as myzip:
        for image in images:
            imagefile = os.path.join(settings.MEDIA_ROOT, str(image.photo))
            # Slugify for safe filenames
            if "WAPF" in comp.event.name or "PrintWest" in comp.event.name:
                if "Mono" in comp.type.type:
                    newname = f"m_WAC_{image.author.firstname} {image.author.surname}_{image.title}.jpg"
                else:
                    newname = f"c_WAC_{image.author.firstname} {image.author.surname}_{image.title}.jpg"
            else:
                newname = f"{slugify(image.author.firstname)}-{slugify(image.author.surname)}_{slugify(image.title)}.jpg"
            myzip.write(imagefile, newname)

    zip_buffer.seek(0)  # Go to the beginning of the BytesIO object

    response = FileResponse(zip_buffer, as_attachment=True, filename=zipname)
    return response

def zip_gallery(request, gallery_pk):
    """Bundles all photos from a gallery into a downloadable ZIP archive.

    Formats filenames with WAPF/PrintWest prefixes when applicable, or as
    ``First Last_Title.jpg`` for standard galleries.

    Args:
        request: The incoming HTTP request.
        gallery_pk: Primary key of the target ``Gallery``.

    Returns:
        FileResponse: Downloadable ZIP file response containing gallery photos.
    """
    gallery = Gallery.objects.get(id=gallery_pk)
    images = Image.objects.filter(galleries=gallery, photo__isnull=False).distinct()

    zip_buffer = io.BytesIO()
    zipname = f"WACC_download_{timezone.now().strftime('%Y%m%d_%H%M%S')}.zip"

    with ZipFile(zip_buffer, 'w') as myzip:
        for image in images:
            imagefile = os.path.join(settings.MEDIA_ROOT, str(image.photo))
            # Slugify for safe filenames
            if "WAPF" in gallery.event.name or "PrintWest" in gallery.event.name:
                if "Mono" in gallery.name:
                    newname = f"m_WAC_{image.author.firstname} {image.author.surname}_{image.title}.jpg"
                else:
                    newname = f"c_WAC_{image.author.firstname} {image.author.surname}_{image.title}.jpg"
            else:
                newname = f"{image.author.firstname} {image.author.surname}_{image.title}.jpg"
            myzip.write(imagefile, newname)

    zip_buffer.seek(0)  # Go to the beginning of the BytesIO object

    response = FileResponse(zip_buffer, as_attachment=True, filename=zipname)
    return response

def pick_a_pic(event_pk):
    """Selects a featured awarded image from an event's Set Digital competition.

    Searches for an image with award type 1 or 4 in the event's ``Set Digital``
    competition.

    Args:
        event_pk: Primary key of the target ``Event``.

    Returns:
        Optional[Image]: Matching awarded ``Image`` instance, or ``None`` if none found.
    """
    comps = Competition.objects.filter(event__id=event_pk, type__type='Set Digital')
    for comp in comps:
        for award_type in [1, 4]:
            image = Image.objects.filter(competitions=comp, award__type=award_type).first()
            if image:
                return image
    return None

@permission_required("main.change_event")
def set_comp_images(request):
    """Iterates over events with competitions and looks up a featured image for each.

    Args:
        request: The incoming HTTP request.

    Returns:
        HttpResponse: HTTP 200 status response.
    """
    for event in Event.objects.filter(competition__isnull = False):
        imageid = pick_a_pic(event.id)
        
    return HttpResponse(200)

@permission_required("main.change_event")
def set_comp_image(request, event_pk):
    """Sets the featured image for a specific event from its competition awards.

    Args:
        request: The incoming HTTP request.
        event_pk: Primary key of the target ``Event``.

    Returns:
        HttpResponse: HTTP 200 status response.
    """
    event = Event.objects.get(id = event_pk)
    imageid = pick_a_pic(event.id)
    if imageid > 0:
        image = Image.objects.get(id = imageid)
        if image.photo:
            event.image = image
            event.save()
    return HttpResponse(200)