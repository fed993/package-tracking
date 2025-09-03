import os
import logging
import smartsheet
import csv
from datetime import datetime
from flask import Flask, render_template, request, jsonify, redirect, url_for, flash
from functools import wraps
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'your-secret-key-here')

# Configuration
SMARTSHEET_ACCESS_TOKEN = os.environ.get('SMARTSHEET_ACCESS_TOKEN')
SHEET_ID = os.environ.get('SHEET_ID', '98G9fw6mJG9X633X4F8GQxQchXr42j5h2v6M4H91')  # Default from your URL
BACKUP_DIR = 'backups'

# Create backup directory if it doesn't exist
os.makedirs(BACKUP_DIR, exist_ok=True)

if not SMARTSHEET_ACCESS_TOKEN:
    logger.warning("SMARTSHEET_ACCESS_TOKEN not set. Set it as an environment variable.")

# Initialize Smartsheet client
ss_client = smartsheet.Smartsheet(SMARTSHEET_ACCESS_TOKEN)

def handle_smartsheet_errors(f):
    """Decorator to handle Smartsheet API errors gracefully"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        try:
            return f(*args, **kwargs)
        except smartsheet.exceptions.SmartsheetException as e:
            logger.error(f"Smartsheet API error: {e}")
            flash(f"Error accessing Smartsheet: {e}", 'error')
            return redirect(url_for('index'))
        except Exception as e:
            logger.error(f"Unexpected error: {e}")
            flash(f"An unexpected error occurred: {e}", 'error')
            return redirect(url_for('index'))
    return decorated_function

def backup_sheet_data(sheet, backup_reason="manual"):
    """Create a CSV backup of the entire sheet"""
    try:
        timestamp = datetime.now().strftime("%I:%M %m/%d/%Y").replace(" 0", " ")  # Human readable format
        timestamp_filename = datetime.now().strftime("%Y%m%d_%H%M%S")  # File-safe format
        filename = f"sheet_backup_{timestamp_filename}_{backup_reason}.csv"
        filepath = os.path.join(BACKUP_DIR, filename)
        
        # Get column headers
        headers = [col.title for col in sheet.columns]
        
        # Prepare data rows
        rows_data = []
        for row in sheet.rows:
            row_data = {}
            # Initialize all columns to empty
            for header in headers:
                row_data[header] = ""
            
            # Fill in actual cell values
            for cell in row.cells:
                # Find column title for this cell
                for col in sheet.columns:
                    if col.id == cell.column_id:
                        # Handle different value types
                        value = cell.value
                        if value is None:
                            value = ""
                        elif isinstance(value, bool):
                            value = "True" if value else "False"
                        else:
                            value = str(value)
                        row_data[col.title] = value
                        break
            
            rows_data.append(row_data)
        
        # Write to CSV
        with open(filepath, 'w', newline='', encoding='utf-8') as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows_data)
        
        logger.info(f"Sheet backup created: {filepath}")
        return {"filename": filename, "timestamp": timestamp}
        
    except Exception as e:
        logger.error(f"Error creating backup: {e}")
        raise

def get_sheet_data():
    """Get sheet data from Smartsheet API"""
    try:
        # Get sheet with all rows and columns
        sheet = ss_client.Sheets.get_sheet(
            SHEET_ID,
            include='columnType'  # Include column type information
        )
        return sheet
    except Exception as e:
        logger.error(f"Error getting sheet data: {e}")
        raise

def get_unique_usernames(sheet):
    """Extract unique usernames from the 'Given to' column"""
    usernames = set()
    given_to_column_id = None
    
    # Find the 'Given to' column
    for column in sheet.columns:
        if column.title.lower() == 'given to':
            given_to_column_id = column.id
            break
    
    if not given_to_column_id:
        logger.warning("'Given to' column not found")
        return []
    
    # Extract usernames from all rows
    for row in sheet.rows:
        for cell in row.cells:
            if cell.column_id == given_to_column_id and cell.value:
                # Handle different value types
                if isinstance(cell.value, str):
                    usernames.add(cell.value.strip())
                else:
                    usernames.add(str(cell.value).strip())
    
    return sorted(list(usernames))

def get_user_packages(sheet, username):
    """Get all packages for a specific user, sorted by confirmation status"""
    packages = []
    given_to_column_id = None
    confirm_column_id = None
    
    # Find column IDs
    column_map = {}
    for column in sheet.columns:
        column_map[column.title.lower()] = column.id
        if column.title.lower() == 'given to':
            given_to_column_id = column.id
        elif column.title.lower() == 'confirm':
            confirm_column_id = column.id
    
    if not given_to_column_id:
        logger.warning("'Given to' column not found")
        return []
    
    # Find rows for the specified user
    for row in sheet.rows:
        given_to_value = None
        row_data = {'row_id': row.id, 'cells': {}, 'confirmed': False}
        
        for cell in row.cells:
            # Find the column title for this cell
            column_title = None
            for col in sheet.columns:
                if col.id == cell.column_id:
                    column_title = col.title
                    break
            
            if column_title:
                # Store cell value and metadata
                cell_data = {
                    'value': cell.value,
                    'display_value': getattr(cell, 'display_value', cell.value),
                    'column_id': cell.column_id
                }
                row_data['cells'][column_title] = cell_data
                
                # Check if this is the 'Given to' column
                if cell.column_id == given_to_column_id:
                    given_to_value = cell.value
                
                # Check if this is the 'Confirm' column
                if cell.column_id == confirm_column_id:
                    row_data['confirmed'] = bool(cell.value)
        
        # Include row if it matches the username
        if given_to_value and str(given_to_value).strip().lower() == username.lower():
            packages.append(row_data)
    
    # Sort packages: unconfirmed first, then confirmed
    packages.sort(key=lambda x: (x['confirmed'], x['row_id']))
    
    return packages

def update_confirm_checkboxes_batch(confirmations):
    """Update multiple confirm checkboxes in a single batch operation"""
    try:
        # First get the sheet to find the confirm column ID (we already have this from initial load)
        sheet = ss_client.Sheets.get_sheet(SHEET_ID)
        confirm_column_id = None
        
        for column in sheet.columns:
            if column.title.lower() == 'confirm':
                confirm_column_id = column.id
                break
        
        if not confirm_column_id:
            raise Exception("'Confirm' column not found")
        
        logger.info(f"Found confirm column ID: {confirm_column_id}")
        
        # Build array of row updates for batch processing
        rows_to_update = []
        for i, confirmation in enumerate(confirmations):
            row_id = confirmation.get('row_id')
            confirmed = confirmation.get('confirmed', False)
            
            logger.info(f"Processing confirmation {i+1}: row_id={row_id}, confirmed={confirmed}")
            
            if row_id:
                # Create cell update
                new_cell = smartsheet.models.Cell()
                new_cell.column_id = confirm_column_id
                new_cell.value = confirmed
                
                # Create row update
                new_row = smartsheet.models.Row()
                new_row.id = row_id
                new_row.cells = [new_cell]
                
                rows_to_update.append(new_row)
                logger.debug(f"Added row {row_id} to batch update")
        
        logger.info(f"Prepared {len(rows_to_update)} rows for batch update")
        
        # Batch update all rows in a single API call
        if rows_to_update:
            # Split into chunks of 500 (API limit) if necessary
            chunk_size = 500
            updated_rows = []
            
            for i in range(0, len(rows_to_update), chunk_size):
                chunk = rows_to_update[i:i + chunk_size]
                logger.info(f"Updating batch of {len(chunk)} rows (rows {i+1}-{i+len(chunk)})")
                
                try:
                    result = ss_client.Sheets.update_rows(SHEET_ID, chunk)
                    logger.info(f"Batch update successful. Result type: {type(result)}")
                    
                    # Handle different response formats
                    if hasattr(result, 'data'):
                        updated_rows.extend(result.data)
                        logger.info(f"Extended with {len(result.data)} rows from result.data")
                    elif hasattr(result, 'result'):
                        updated_rows.extend(result.result)
                        logger.info(f"Extended with {len(result.result)} rows from result.result")
                    elif isinstance(result, list):
                        updated_rows.extend(result)
                        logger.info(f"Extended with {len(result)} rows from result list")
                    else:
                        logger.warning(f"Unexpected result format: {result}")
                        updated_rows.append(result)
                        
                except Exception as chunk_error:
                    logger.error(f"Error updating chunk {i//chunk_size + 1}: {chunk_error}")
                    logger.error(f"Chunk details: {[{'id': row.id, 'cells': len(row.cells)} for row in chunk]}")
                    raise
            
            logger.info(f"Batch update completed successfully. Total updated rows: {len(updated_rows)}")
            return updated_rows
        else:
            logger.warning("No rows to update")
            return []
        
    except Exception as e:
        logger.error(f"Error in batch update: {e}")
        logger.error(f"Exception type: {type(e)}")
        logger.error(f"Exception args: {e.args}")
        import traceback
        logger.error(f"Full traceback: {traceback.format_exc()}")
        raise

@app.route('/')
def index():
    """Main page with username selection"""
    if not SMARTSHEET_ACCESS_TOKEN:
        return render_template('error.html', 
                             error="Smartsheet Access Token not configured. Please set SMARTSHEET_ACCESS_TOKEN environment variable.")
    
    try:
        sheet = get_sheet_data()
        usernames = get_unique_usernames(sheet)
        return render_template('index.html', usernames=usernames)
    except Exception as e:
        logger.error(f"Error loading index page: {e}")
        return render_template('error.html', error=str(e))

@app.route('/api/usernames')
@handle_smartsheet_errors
def api_usernames():
    """API endpoint to get all usernames (for searchable dropdown)"""
    sheet = get_sheet_data()
    usernames = get_unique_usernames(sheet)
    return jsonify(usernames)

@app.route('/api/packages/<username>')
@handle_smartsheet_errors
def api_packages(username):
    """API endpoint to get packages for a specific user"""
    sheet = get_sheet_data()
    packages = get_user_packages(sheet, username)
    return jsonify(packages)

@app.route('/confirm_receipt', methods=['POST'])
def confirm_receipt():
    """Handle receipt confirmation with batch processing"""
    try:
        data = request.get_json()
        
        if not data or 'confirmations' not in data:
            return jsonify({'error': 'Invalid request data'}), 400
        
        confirmations = data['confirmations']
        logger.info(f"Received {len(confirmations)} confirmations to process")
        
        backup_info = None
        
        try:
            # Create backup before making changes
            sheet = get_sheet_data()
            backup_info = backup_sheet_data(sheet, "before_confirmation_update")
            logger.info(f"Backup created: {backup_info['filename']}")
        except Exception as e:
            logger.warning(f"Failed to create backup: {e}")
            backup_info = None
        
        # Perform batch update
        logger.info(f"Starting batch update of {len(confirmations)} rows")
        start_time = datetime.now()
        
        updated_rows = update_confirm_checkboxes_batch(confirmations)
        
        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()
        logger.info(f"Batch update completed in {duration:.2f} seconds")
        
        return jsonify({
            'success': True,
            'message': f"Successfully updated {len(updated_rows)} rows in {duration:.1f} seconds",
            'backup_info': backup_info,
            'duration_seconds': round(duration, 2),
            'rows_updated': len(updated_rows)
        })
        
    except Exception as e:
        logger.error(f"Batch update failed: {e}")
        return jsonify({
            'success': False,
            'message': f"Batch update failed: {str(e)}"
        }), 500
    
@app.route('/<username>')
@handle_smartsheet_errors
def view_packages(username):
    """View packages for a specific user"""
    sheet = get_sheet_data()
    packages = get_user_packages(sheet, username)
    
    if not packages:
        flash(f"No packages found for user: {username}", 'info')
        return redirect(url_for('index'))
    
    return render_template('packages.html', username=username, packages=packages)

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8457, debug=True)