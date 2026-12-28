import pandas as pd
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import LabelEncoder, StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.tree import DecisionTreeClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.svm import SVC
from sklearn.metrics import accuracy_score
import joblib
import os

# Load dataset
df = pd.read_csv("dataset/air_quality.csv")

# Features
X = df[['CO', 'NO2', 'SO2', 'O3', 'PM2.5', 'PM10']]

# Target
y = df['Type']

# Encode labels
encoder = LabelEncoder()
y = encoder.fit_transform(y)

# Scaling
scaler = StandardScaler()
X = scaler.fit_transform(X)

# Split dataset
X_train, X_test, y_train, y_test = train_test_split(
    X, y, test_size=0.2, random_state=42
)

# Models
models = {
    "Logistic": LogisticRegression(),
    "Decision": DecisionTreeClassifier(),
    "RandomForest": RandomForestClassifier(),
    "SVM": SVC()
}

# Create folder
os.makedirs("trained_models", exist_ok=True)

# Train models
for name, model in models.items():

    model.fit(X_train, y_train)

    prediction = model.predict(X_test)

    accuracy = accuracy_score(y_test, prediction)

    print(f"{name} Accuracy: {accuracy * 100:.2f}%")

    joblib.dump(model, f"trained_models/{name}.pkl")

# Save scaler
joblib.dump(scaler, "trained_models/scaler.pkl")

print("Training Completed")