from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from django import forms
from django.forms import formset_factory, BaseModelFormSet, BaseInlineFormSet, modelformset_factory
from django.forms.widgets import SplitDateTimeWidget
from django.core.exceptions import ValidationError, ObjectDoesNotExist
from .models import *
from .utils import setTitleCase, checkWidth, checkHeight, checkOneEntry, checkMono

# class EventUploadForm(forms.ModelForm):
    
#     def __init__(self, *args, **kwargs):
#         super().__init__(*args, **kwargs)
#         for visible in self.visible_fields():
#             visible.field.widget.attrs['class'] = 'form-control'
#             visible.field.widget.attrs['placeholder'] = visible.field.label
#             visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'
    
#     class Meta:
#         model = Event
#         fields = [ 'description', 'file', 'image']

class EventUploadForm(forms.ModelForm):
    existing_image = forms.ModelChoiceField(
        queryset=Image.objects.all(),
        required=False,
        label="Select Existing Image",
        widget=forms.Select(attrs={'class': 'form-control', 'aria-describedby': 'existingImageFeedback'})
    )
    new_image = forms.ImageField(
        required=False,
        label="Upload New Image",
        widget=forms.ClearableFileInput(attrs={'class': 'form-control', 'aria-describedby': 'newImageFeedback'})
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for visible in self.visible_fields():
            visible.field.widget.attrs['placeholder'] = visible.field.label

    class Meta:
        model = Event
        fields = ['description', 'file']

    # def clean(self):
    #     cleaned_data = super().clean()
    #     existing_image = cleaned_data.get('existing_image')
    #     new_image = cleaned_data.get('new_image')

    #     if not existing_image and not new_image:
    #         raise forms.ValidationError("Please either select an existing image or upload a new one.")

        # return cleaned_data

class EventAdminForm(forms.ModelForm):
    existing_file = forms.ChoiceField(
        choices=[],
        required=False,
        label="Select an existing file"
    )

    class Meta:
        model = Event
        fields = [
            'name',
            'description',
            'starts',
            'ends',
            'existing_file',   # <-- manually place it BEFORE
            'file',            # <-- upload field
            'image',
            'hide_from_members_until',
            'hide_from_public',
            'extra_viewers',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # build a list of distinct previously used file paths
        files = (
            Event.objects.exclude(file="")
            .exclude(file__isnull=True)
            .values_list('file', flat=True)
            .distinct()
        )

        self.fields['existing_file'].choices = [("", "---")] + [
            (f, f.split("/")[-1]) for f in files
        ]

    def clean(self):
        cleaned = super().clean()

        existing = cleaned.get('existing_file')

        # If user selected a file AND didn't upload a new one
        if existing and not cleaned.get("file"):
            cleaned["file"] = existing

        return cleaned

class ImageForm(forms.ModelForm):
    
    def __init__(self, *args, **kwargs):
        source_view = kwargs.pop('source_view', None)
        gallery = kwargs.pop('gallery', None)
        pk = kwargs.pop('pk', None)
        super().__init__(*args, **kwargs)
        if source_view ==  'enter_competition':
            author_fixed = True
        if source_view == 'add_images':
            author_fixed = False
        for visible in self.visible_fields():
            visible.field.widget.attrs['class'] = 'form-control'
            visible.field.widget.attrs['placeholder'] = visible.field.label
            visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'
        self.fields['print'].widget.attrs['hidden'] = True
        self.fields['photo'].widget.attrs['class'] = 'form-control form-control-lg'
        self.fields['photo'].widget.attrs['id'] = 'fileInput'
        self.fields['author'].empty_label = '-Select Author-'
        if pk:
            if gallery:
                gallery = Gallery.objects.get(id = pk)
            else:
                competition = Competition.objects.get(id=pk)
                if "print" in competition.type.type.lower():
                    self.fields['print'].initial = True
        if author_fixed:
            self.fields['author'].widget = forms.HiddenInput()
        else:
            self.fields['author'].queryset = Person.objects.filter(member__current=True)
            self.fields['photo'].widget = forms.HiddenInput()
        
    def clean_title(self):
        title = self.cleaned_data.get('title')
        if title:
            title = setTitleCase(title)
        return title
    
 
    def clean_photo(self):
        photo = self.cleaned_data.get('photo')
        author = self.cleaned_data.get('author')
        try:
            competition = self.initial['competition']
            if photo:
                for rule in competition.type.rules.all():
                    if '<= 1920px wide' in rule.rule:
                        if checkWidth(photo):
                            pass
                        else:
                            raise ValidationError("Image is more than 1920 pixels wide")
                    if '<= 1200px high' in rule.rule:
                        if checkHeight(photo):
                            pass
                        else:
                            raise ValidationError("Image is more than 1200 pixels high")
                    if 'One Entry' in rule.rule:
                        if checkOneEntry(author, competition):
                            pass
                        else:
                            raise ValidationError("You have already uploaded an image to this competition")
                    if 'Mono' in rule.rule:
                        if checkMono(photo):
                            pass
                        else:
                            raise ValidationError("This isn't a monochrome image")
                    elif 'Colour' in rule.rule:
                        if checkMono(photo):
                            raise ValidationError("This isn't a colour image")
                        else:
                            pass
        except Exception as e:
            print(f"Error: {e}")
        return photo      
    
    class Meta:
        model = Image
        fields = ['title', 'author', 'photo', 'print']  # List the fields you want to display in the form

class PhotoForm(forms.ModelForm):
    
    class Meta:
        model = Image
        fields = ('photo',)

class ExistingImageForm(forms.Form):
    existing_images = forms.ModelMultipleChoiceField(
        queryset=Image.objects.none(),
        widget=forms.SelectMultiple(attrs={'class': 'form-control select2'}),
        required=False,
        label="Select Existing Images"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # On POST, bind queryset to all images (so validation works)
        if self.is_bound:
            self.fields["existing_images"].queryset = Image.objects.all()

class CompForm(forms.ModelForm):
    
    def __init__(self, *args, **kwargs):
        self.event_id = kwargs.pop('event_id', None)
        super(CompForm, self).__init__(*args, **kwargs)
        # Set default dates
        tz = ZoneInfo('Australia/Perth')
        event = Event.objects.get(id=self.event_id)
        # for visible in self.visible_fields():
        #     visible.field.widget.attrs['class'] = 'form-control'
        #     visible.field.widget.attrs['placeholder'] = visible.field.label
        #     visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'
        self.fields['judge_awards'].widget.attrs['class'] = 'form-check-input form-check-inline'
        self.fields['members_vote'].widget.attrs['class'] = 'form-check-input form-check-inline'
        self.fields['display_all'].widget.attrs['class'] = 'form-check-input form-check-inline'
        self.fields['display_awarded'].widget.attrs['class'] = 'form-check-input form-check-inline'
        self.fields['open_for_entries'].initial = datetime(int(event.starts.year), 1, 1, 6, 0, 0, tzinfo=tz)
        self.fields['entries_close'].initial = event.starts - timedelta(8)
        self.fields['open_for_judging'].initial = event.starts - timedelta(6)
        self.fields['judging_closes'].initial = event.starts - timedelta(6)
        # Restrict subjects to ones for this year + open
        current_year = datetime.now().year
        self.fields['subject'].queryset = Subject.objects.filter(year=current_year)
        self.fields['subject'].queryset |= Subject.objects.filter(subject='Open Colour')
        # Set initial value to open as that's the most common one
        self.fields['subject'].initial = Subject.objects.get(subject='Open Colour')
        self.fields['type'].queryset = CompetitionType.objects.filter(active = True)
        self.fields['judge'].queryset = Judge.objects.filter(current = True)
        # Hide event input as it's already set
        self.fields['event'].widget = forms.HiddenInput()
               
        try:
            if self.event_id is not None:
                self.fields['event'].initial = Event.objects.get(id=self.event_id)
        except ObjectDoesNotExist:
            print("Event matching query does not exist.")
        
    class Meta:
        model = Competition
        exclude = ['images',]        
        
class CompetitionNightSetupForm(forms.Form):
 
    COLOUR_CHOICES = [('colour', 'Colour'), ('mono', 'Monochrome')]

    colour_or_mono = forms.ChoiceField(choices=COLOUR_CHOICES)
    if datetime.now().month > 8:
        set_subject = forms.ModelMultipleChoiceField(queryset=Subject.objects.filter(year=datetime.now().year + 1))
    else:
        set_subject = forms.ModelMultipleChoiceField(queryset=Subject.objects.filter(year=datetime.now().year))
    # competition_types = CompetitionType.objects.all()  # Assuming you want all competition types

class PrintImageEditForm(forms.ModelForm):
    id = forms.IntegerField(widget=forms.HiddenInput)
    # expose Image fields
    title = forms.CharField()
    author = forms.ModelChoiceField(
        queryset=Member.objects.filter(current=True),
        required=False
    )

    class Meta:
        model = PrintImage
        fields = ['id', 'number']

    def __init__(self, *args, **kwargs):
        self.competition = kwargs.pop('competition', None)
        super().__init__(*args, **kwargs)
        
        if self.instance.pk:
            self.fields['title'].initial = self.instance.image.title
            self.fields['author'].initial = self.instance.image.author

    def save(self, commit=True):
        print_image = super().save(commit=False)

        image = print_image.image
        image.title = self.cleaned_data['title']
        image.author = self.cleaned_data['author'].person

        if commit:
            image.save()
            print_image.save()

        return print_image
    
    def clean_number(self):
        if self.cleaned_data.get('DELETE'):
            return self.cleaned_data.get('number')

        number = self.cleaned_data['number']

        if not self.competition:
            return number

        qs = PrintImage.objects.filter(
            competition=self.competition,
            number=number
        ).exclude(pk=self.instance.pk)

        if qs.exists():
            raise forms.ValidationError(
                f"Print number {number} already exists in this competition."
            )

        return number

class BasePrintImageFormSet(BaseModelFormSet):
    def __init__(self, *args, **kwargs):
        self.competition = kwargs.pop('competition')
        super().__init__(*args, **kwargs)

        for form in self.forms:
            form.competition = self.competition


PrintImageFormSet = modelformset_factory(
    PrintImage,
    form=PrintImageEditForm,
    formset=BasePrintImageFormSet,
    extra=0,
    can_delete=True
)

class JudgeAwardForm(forms.Form):
    title = forms.CharField(widget=forms.TextInput(attrs={'readonly': 'readonly'}), required=False)
    author = forms.CharField(widget=forms.TextInput(attrs={'readonly': 'readonly'}), required=False)
    award_type = forms.ModelChoiceField(queryset=AwardType.objects.filter(awarded_by__judge=True), label='Select Award', required=False)
    image_id = forms.IntegerField(widget=forms.HiddenInput())
    competition_id = forms.IntegerField(widget=forms.HiddenInput())


JudgeAwardFormSet = formset_factory(JudgeAwardForm, extra=0)

class MemberAwardForm(forms.Form):
    title = forms.CharField(widget=forms.TextInput(attrs={'readonly': 'readonly'}), required=False)
    author = forms.CharField(widget=forms.TextInput(attrs={'readonly': 'readonly'}), required=False)
    award_type = forms.ModelChoiceField(queryset=AwardType.objects.filter(awarded_by__members=True), label='Select Award', required=False)
    image_id = forms.IntegerField(widget=forms.HiddenInput())
    competition_id = forms.IntegerField(widget=forms.HiddenInput())

MemberAwardFormSet = formset_factory(MemberAwardForm, extra=0)

class PrintVoteForm(forms.Form):
    competition_id = forms.IntegerField(widget=forms.HiddenInput())
    voter_id = forms.IntegerField(widget=forms.HiddenInput(),
                                  required=False
                                  )
    first_place = forms.IntegerField(label="1st", min_value=1,
                                     widget=forms.NumberInput(attrs={
                                        "inputmode": "numeric",
                                        "pattern": "[0-9]*",
                                        "class": "vote-input",
                                    }))
    second_place = forms.IntegerField(label="2nd", min_value=1,
                                     widget=forms.NumberInput(attrs={
                                        "inputmode": "numeric",
                                        "pattern": "[0-9]*",
                                        "class": "vote-input",
                                    }))
    third_place = forms.IntegerField(label="3rd", min_value=1,
                                     widget=forms.NumberInput(attrs={
                                        "inputmode": "numeric",
                                        "pattern": "[0-9]*",
                                        "class": "vote-input",
                                    }))

    def __init__(self, *args, require_voter=True, **kwargs):
        self.require_voter = require_voter
        super().__init__(*args, **kwargs)

        if require_voter:
            self.fields["voter_id"].required = True
        else:
            self.fields.pop("voter_id") 

    def clean(self):
        cleaned_data = super().clean()

        first = cleaned_data.get("first_place")
        second = cleaned_data.get("second_place")
        third = cleaned_data.get("third_place")

        votes = [first, second, third]

        # Ignore None values (in case fields become optional later)
        votes = [v for v in votes if v is not None]

        if len(votes) != len(set(votes)):
            raise ValidationError(
                "You cannot vote for the same print more than once."
            )

        return cleaned_data

class CompImageRankingForm(forms.ModelForm):
    id = forms.IntegerField(widget=forms.HiddenInput)
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['ranking'].required = False
        self.fields['comment'].required = False
    
    class Meta:
        model = ImageCompetitionRanking
        fields = ['id','ranking', 'comment']
        widgets = {
            'comment': forms.Textarea(
                attrs={
                    'class': 'form-control form-control-sm',
                    'rows': 3,
                    'style': 'min-height: auto; height: 100px; resize: vertical;',
                }
            )
        }

class BaseCompRankingFormSet(BaseModelFormSet):
    def __init__(self, *args, **kwargs):
        self.competition = kwargs.pop('competition')
        super().__init__(*args, **kwargs)

        for form in self.forms:
            form.competition = self.competition

CompRankingFormSet = modelformset_factory(
    ImageCompetitionRanking,
    form=CompImageRankingForm,
    formset=BaseCompRankingFormSet,
    extra=0,
    can_delete=True
)


class UserForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for visible in self.visible_fields():
            visible.field.widget.attrs['class'] = 'form-control'
            visible.field.widget.attrs['placeholder'] = visible.field.label
            visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'

    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'email')

class PersonForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for visible in self.visible_fields():
            visible.field.widget.attrs['class'] = 'form-control'
            visible.field.widget.attrs['placeholder'] = visible.field.label
            visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'
            
    class Meta:
        model = Person
        exclude = ('user','firstname', 'surname')

class MemberForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for visible in self.visible_fields():
            visible.field.widget.attrs['class'] = 'form-control'
            visible.field.widget.attrs['placeholder'] = visible.field.label
            visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'

    class Meta:
        model = Member
        exclude = ('person', 'joined', 'current')

class CompetitionJudgeForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for visible in self.visible_fields():
            visible.field.widget.attrs['class'] = 'form-control'
            visible.field.widget.attrs['placeholder'] = visible.field.label
            visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'
    
    class Meta:
        model = Competition
        fields = [ 'judge', ]

class EndOfYearEntryForm(forms.Form):
    image_id = forms.IntegerField(widget=forms.HiddenInput())
    competition = forms.ModelChoiceField(
        queryset = Competition.objects.filter(
            type__type__contains='End of Year',  
            type__active=True
        ),
        required=False,
        label='Select End of Year Competition'                                        
    )

class ImageSelectionForm(forms.Form):
    images = forms.ModelMultipleChoiceField(
        queryset=Image.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False
    )
 
    def __init__(self, user=None, user_images=None, competition=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['images'].queryset = user_images
        self.competition = competition
        self.user = user
   
    def clean_images(self):
        images = self.cleaned_data.get('images')
        if len(images) > 3:
            raise forms.ValidationError("You can only enter up to 3 images")
        return images
    
class EoyPrintSelectionForm(forms.Form):
    images = forms.ModelMultipleChoiceField(
        queryset=Image.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False
    )
 
    def __init__(self, user=None, user_images=None, competition=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['images'].queryset = user_images
        self.competition = competition
        self.user = user

class GalleryAddForm(forms.ModelForm):
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['extra_viewers'].queryset = Person.objects.filter(member__current=True)
        for visible in self.visible_fields():
            visible.field.widget.attrs['class'] = 'form-control'
            if any(word in visible.name for word in ["after", "until", "from"]):
                visible.field.widget.input_type = 'datetime-local'
            visible.field.widget.attrs['placeholder'] = visible.field.label
            visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'

    class Meta:
        model = Gallery
        exclude = ['event', 'images']

class GallerySelectionForm(forms.Form):
    images = forms.ModelMultipleChoiceField(
        queryset=Image.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False
    )
    out_gallery = forms.ModelChoiceField(
        queryset=Gallery.objects.none(),
        required=False,
        label="Destination Gallery"
    )
 
    def __init__(self, user=None, images=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['images'].queryset = images
        self.fields['out_gallery'].queryset = Gallery.objects.filter(event__starts__year__gte = datetime.now().year)
        self.user = user

class NewsletterForm(forms.ModelForm):
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for visible in self.visible_fields():
            visible.field.widget.attrs['class'] = 'form-control'
            if any(word in visible.name for word in ["date"]):
                visible.field.widget.input_type = 'datetime-local'
            visible.field.widget.attrs['placeholder'] = visible.field.label
            visible.field.widget.attrs['aria-describedby'] = visible.name + 'Feedback'

    class Meta:
        model = Newsletter
        fields = ('issue_date', 'file')