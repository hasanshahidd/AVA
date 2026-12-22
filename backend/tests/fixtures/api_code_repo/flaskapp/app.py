from flask import Flask, Blueprint
from flask_login import login_required
import pickle
import urllib.request

app = Flask(__name__)
bp = Blueprint("loans", __name__, url_prefix="/loans")


@bp.route("/<int:loan_id>", methods=["GET", "DELETE"])
@login_required
def loan(loan_id):
    return {}


@app.route("/public/branches")
def branches():
    raw = urllib.request.urlopen("https://branches.example-branch.com/all")
    return pickle.loads(raw.read())


app.register_blueprint(bp, url_prefix="/api")
