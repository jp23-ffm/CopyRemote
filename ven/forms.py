from django import forms
from .models import ServerAnnotation

class AnnotationForm(forms.ModelForm):
    type = forms.CharField(
        required=False,
        widget=forms.Select(choices=[
            ('', 'Select type'),
            ('ERROR', 'ERROR'),
            ('INFO', 'INFO'),
            ('WARNING', 'WARNING'),
            ('OBSO', 'OBSO (obsolescence)'),
            ('OTHER', 'OTHER'),
        ], attrs={
            'class': 'annotation-type',
            'id': 'annotation-type'
        })
    )

    class Meta:
        model = ServerAnnotation
        fields = ['notes', 'servicenow']
        widgets = {
            'notes': forms.Textarea(attrs={
                'rows': 4,
                'placeholder': 'Add annotation for this server...',
                'class': 'annotation-textarea',
                'id': 'annotation-notes'
            }),
            'servicenow': forms.TextInput(attrs={
                'placeholder': 'Enter ServiceNow RITM number...',
                'class': 'annotation-servicenow',
                'id': 'annotation-servicenow'
            })
        }
        labels = {
            'notes': 'Annotation',
            'servicenow': 'ServiceNow RITM'
        }

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.type = self.cleaned_data.get('type')
        if commit:
            instance.save()
        return instance
        
        
# Form for CSV file upload
class CsvUploadForm(forms.Form):
    csv_file = forms.FileField(label="Select a CSV file")
    
